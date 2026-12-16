"""Compressor JPEG independente, versao 0.1 (0.1.1: --arquivos e tempo por foto;
0.1.2: tentativas da busca binaria sem optimize=True, so a final otimiza -- mesmo
resultado, bem mais rapido; 0.1.3: marca interna (segmento COM) em todo arquivo
gravado, para detectar e pular quem ja passou pelo compressor mesmo com outro
nome -- ver tem_marca/adicionar_marca).

Reencoda JPEGs com Pillow escolhendo, por busca binaria, a menor qualidade cujo
resultado decodificado fica acima de um limite de PSNR em relacao ao original
(luminancia e RGB). Os segmentos de metadados do original (APP0-APP15 e COM:
EXIF, XMP, ICC, IPTC etc.) sao copiados byte a byte para a saida. Os pixels nao
sao rotacionados, entao a orientacao EXIF continua valida.

Regras de seguranca:
- os originais so sao lidos (o SHA-256 e conferido antes e depois);
- a saida nunca sobrescreve um arquivo existente (abre com modo "xb");
- a pasta de saida nao pode ser a de entrada;
- se nao houver ganho de tamanho, o arquivo e pulado e registrado como "sem ganho".

Uso:
    python compressor_jpeg.py ENTRADA SAIDA [--limite N] [--psnr 40] [--qmin 60] [--qmax 95]
                              [--progressivo] [--relatorio relatorio.json]
                              [--arquivos A.JPG B.JPG ...]
"""
import argparse
import hashlib
import io
import json
import struct
import sys
import time
from pathlib import Path

from PIL import Image, ImageChops, ImageStat, JpegImagePlugin

VERSAO = "0.1.3"
EXTENSOES = {".jpg", ".jpeg"}
APP_MIN, APP_MAX, COM = 0xE0, 0xEF, 0xFE
SEM_TAMANHO = {0x01, *range(0xD0, 0xD8)}  # TEM e RSTn
MARCA_PREFIXO = b"CampinhaMinify\x00"  # assinatura do segmento COM que marca um arquivo ja comprimido


# ---------------------------------------------------------------- estrutura JPEG
def segmentos(dados):
    """Lista (marcador, bytes_do_segmento) ate o SOS inclusive, e o resto do arquivo."""
    if dados[:2] != b"\xff\xd8":
        raise ValueError("nao e JPEG (sem SOI)")
    pos, lista = 2, []
    while pos < len(dados):
        if dados[pos] != 0xFF:
            raise ValueError(f"marcador invalido no offset {pos}")
        while dados[pos] == 0xFF:  # bytes de preenchimento
            pos += 1
        marcador = dados[pos]
        pos += 1
        if marcador in SEM_TAMANHO:
            lista.append((marcador, b"\xff" + bytes([marcador])))
            continue
        tamanho = struct.unpack(">H", dados[pos:pos + 2])[0]
        seg = b"\xff" + bytes([marcador]) + dados[pos:pos + tamanho]
        pos += tamanho
        lista.append((marcador, seg))
        if marcador == 0xDA:  # SOS: o restante e dado entropico + EOI
            return lista, dados[pos:]
    raise ValueError("JPEG sem SOS")


def eh_metadado(marcador):
    return APP_MIN <= marcador <= APP_MAX or marcador == COM


def eh_mpf(seg):
    return seg[1] == 0xE2 and seg[4:8] == b"MPF\x00"


def fim_da_imagem(resto):
    """Separa o dado entropico ate o EOI de eventuais bytes anexados depois (ex.: previas MPF)."""
    # No dado entropico todo 0xFF vem seguido de 0x00 ou RSTn, entao o primeiro FFD9 e o EOI.
    i = resto.find(b"\xff\xd9")
    if i < 0:
        return resto, b""
    return resto[:i + 2], resto[i + 2:]


def transplantar_metadados(original, codificado):
    """Monta SOI + metadados do original + tabelas/scan do codificado."""
    seg_o, _ = segmentos(original)
    seg_c, resto_c = segmentos(codificado)
    # O APP14 Adobe diz ao decodificador como interpretar as cores. So mantemos o do
    # original se ele indicar a mesma transformada que o codificador usou.
    adobe_c = [s for m, s in seg_c if m == 0xEE and s[4:9] == b"Adobe"]
    transf_c = adobe_c[0][15] if adobe_c else 1  # sem APP14, 3 canais = YCbCr
    def manter(s):
        if eh_mpf(s):
            return False
        if s[1] == 0xEE and s[4:9] == b"Adobe" and len(s) > 15:
            return s[15] == transf_c
        return True
    meta = [s for m, s in seg_o if eh_metadado(m) and manter(s)]
    descartados = [s for m, s in seg_o if eh_metadado(m) and eh_mpf(s)]
    if adobe_c and not any(s[1] == 0xEE for s in meta):
        meta += adobe_c
    corpo = [s for m, s in seg_c if not eh_metadado(m)]
    return b"\xff\xd8" + b"".join(meta) + b"".join(corpo) + resto_c, len(descartados)


def tem_marca(dados):
    """True se o JPEG ja tem a marca do Minify (independente do nome do arquivo) --
    usado para nao recomprimir algo que ja passou por aqui antes (ex.: a mesma pasta
    sendo arrastada de novo por engano)."""
    try:
        seg, _ = segmentos(dados)
    except (ValueError, IndexError, struct.error):
        return False
    return any(m == COM and s[4:4 + len(MARCA_PREFIXO)] == MARCA_PREFIXO for m, s in seg)


def adicionar_marca(dados):
    """Insere um segmento COM com a marca do Minify, logo apos os metadados
    transplantados (JFIF/EXIF continuam na frente, como os leitores esperam)."""
    seg, resto = segmentos(dados)
    carga = MARCA_PREFIXO + VERSAO.encode()
    marca = b"\xff" + bytes([COM]) + struct.pack(">H", len(carga) + 2) + carga
    pos = 0
    for i, (m, _) in enumerate(seg):
        if eh_metadado(m):
            pos = i + 1
    novos = seg[:pos] + [(COM, marca)] + seg[pos:]
    return b"\xff\xd8" + b"".join(s for _, s in novos) + resto


def classificar(seg):
    m, carga = seg[1], seg[4:]
    if m == 0xE0 and carga.startswith(b"JFIF\x00"):
        return "JFIF"
    if m == 0xE1 and carga.startswith(b"Exif\x00\x00"):
        return "EXIF"
    if m == 0xE1 and carga.startswith(b"http://ns.adobe.com/xap/1.0/\x00"):
        return "XMP"
    if m == 0xE1 and carga.startswith(b"http://ns.adobe.com/xmp/extension/\x00"):
        return "XMP estendido"
    if m == 0xE2 and carga.startswith(b"ICC_PROFILE\x00"):
        return "ICC"
    if m == 0xE2 and carga.startswith(b"MPF\x00"):
        return "MPF"
    if m == 0xED and carga.startswith(b"Photoshop 3.0\x00"):
        return "IPTC/Photoshop"
    if m == 0xEE and carga.startswith(b"Adobe"):
        return "Adobe"
    if m == COM:
        return "Comentario"
    return f"APP{m - APP_MIN}"


def metadados_por_tipo(dados):
    seg, _ = segmentos(dados)
    tipos = {}
    for m, s in seg:
        if eh_metadado(m):
            tipos.setdefault(classificar(s), []).append(s)
    return tipos


# ---------------------------------------------------------------- qualidade
def psnr(a, b):
    """PSNR em dB por banda e media, usando o RMS da diferenca absoluta."""
    rms = ImageStat.Stat(ImageChops.difference(a, b)).rms
    mse = sum(r * r for r in rms) / len(rms)
    if mse == 0:
        return float("inf")
    import math
    return 10 * math.log10(255 * 255 / mse)


def subamostragem(img):
    s = JpegImagePlugin.get_sampling(img)
    return s if s in (0, 1, 2) else 2


def codificar(img, qualidade, sub, progressivo, otimizar=True):
    # otimizar=False (usado nas tentativas da busca binaria) e bem mais rapido e nao muda
    # o PSNR (tabela de Huffman nao afeta os pixels decodificados); so a tentativa final
    # vencedora e reencodada com otimizar=True, para o arquivo gravado ficar menor.
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=qualidade, subsampling=sub, optimize=otimizar, progressive=progressivo)
    return buf.getvalue()


def avaliar(ref_rgb, ref_y, dados):
    with Image.open(io.BytesIO(dados)) as d:
        rgb = d.convert("RGB")
    return psnr(ref_y, rgb.convert("YCbCr").getchannel("Y")), psnr(ref_rgb, rgb)


def comprimir(original, alvo, qmin, qmax, progressivo):
    with Image.open(io.BytesIO(original)) as img:
        img.load()
        sub = subamostragem(img)
        modo = img.mode
        ref_rgb = img.convert("RGB")
        ref_y = ref_rgb.convert("YCbCr").getchannel("Y")
        fonte = img if modo in ("L", "RGB", "CMYK") else ref_rgb
        melhor_q = None
        lo, hi = qmin, qmax
        while lo <= hi:  # menor qualidade com PSNR(Y) e PSNR(RGB) >= alvo (tentativas sem optimize: mais rapido)
            q = (lo + hi) // 2
            dados = codificar(fonte, q, sub, progressivo, otimizar=False)
            py, prgb = avaliar(ref_rgb, ref_y, dados)
            if py >= alvo and prgb >= alvo:
                melhor_q = q
                hi = q - 1
            else:
                lo = q + 1
        q_final = melhor_q if melhor_q is not None else qmax
        # reencode final com optimize=True: mesmos pixels/PSNR, arquivo menor
        dados = codificar(fonte, q_final, sub, progressivo, otimizar=True)
        py, prgb = avaliar(ref_rgb, ref_y, dados)
        melhor = (q_final, dados, py, prgb)
    return melhor, sub, modo


# ---------------------------------------------------------------- execucao
def sha256(dados):
    return hashlib.sha256(dados).hexdigest()


def orientacao(dados):
    with Image.open(io.BytesIO(dados)) as img:
        return img.getexif().get(0x0112), img.size


def processar(origem, destino, args):
    original = origem.read_bytes()
    h_antes = sha256(original)
    linha = {"arquivo": origem.name, "bytes_antes": len(original), "sha256_original": h_antes}
    if tem_marca(original):
        linha["status"] = "pulado: ja comprimida pelo Minify"
        return linha
    if destino.exists():
        linha["status"] = "pulado: saida ja existe"
        return linha
    (q, dados, py, prgb), sub, modo = comprimir(original, args.psnr, args.qmin, args.qmax, args.progressivo)
    final, mpf_descartado = transplantar_metadados(original, dados)
    _, anexo = fim_da_imagem(segmentos(original)[1])
    linha.update(qualidade=q, psnr_y=round(py, 2), psnr_rgb=round(prgb, 2),
                 subamostragem={0: "4:4:4", 1: "4:2:2", 2: "4:2:0"}[sub], modo=modo,
                 mpf_descartado=bool(mpf_descartado), bytes_anexados_descartados=len(anexo) if mpf_descartado else 0)
    if len(final) >= len(original):
        linha["status"] = "sem ganho: nao gravado"
        return linha
    final = adicionar_marca(final)
    with open(destino, "xb") as saida:  # nunca sobrescreve
        saida.write(final)
    gravado = destino.read_bytes()
    o_ori, d_ori = orientacao(original)
    o_out, d_out = orientacao(gravado)
    meta_o, meta_d = metadados_por_tipo(original), metadados_por_tipo(gravado)
    linha.update(
        status="gravado", bytes_depois=len(gravado),
        reducao_pct=round(100 * (1 - len(gravado) / len(original)), 1),
        dimensoes_antes=list(d_ori), dimensoes_depois=list(d_out),
        orientacao_antes=o_ori, orientacao_depois=o_out,
        metadados={t: ("identico" if meta_d.get(t) == v else "ausente" if t not in meta_d else "diferente")
                   for t, v in meta_o.items()},
        sha256_saida=sha256(gravado),
        original_intacto=sha256(origem.read_bytes()) == h_antes,
    )
    return linha


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("entrada", type=Path)
    p.add_argument("saida", type=Path)
    p.add_argument("--limite", type=int, default=0, help="processar so os N primeiros por nome (0 = todos)")
    p.add_argument("--arquivos", nargs="+", help="processar so estes nomes de arquivo da entrada")
    p.add_argument("--psnr", type=float, default=40.0, help="PSNR minimo em dB (padrao 40)")
    p.add_argument("--qmin", type=int, default=60)
    p.add_argument("--qmax", type=int, default=95)
    p.add_argument("--progressivo", action="store_true")
    p.add_argument("--relatorio", type=Path, help="grava o relatorio JSON neste caminho (sem sobrescrever)")
    args = p.parse_args()

    entrada, saida = args.entrada.resolve(), args.saida.resolve()
    if not entrada.is_dir() or not saida.is_dir():
        sys.exit("Entrada e saida devem ser pastas existentes")
    if entrada == saida:
        sys.exit("A pasta de saida nao pode ser a de entrada")
    if not 1 <= args.qmin <= args.qmax <= 100:
        sys.exit("Faixa de qualidade invalida")
    arquivos = sorted((f for f in entrada.iterdir() if f.is_file() and f.suffix.lower() in EXTENSOES),
                      key=lambda f: f.name.casefold())
    if args.arquivos:
        pedidos = {n.casefold() for n in args.arquivos}
        arquivos = [f for f in arquivos if f.name.casefold() in pedidos]
        faltando = pedidos - {f.name.casefold() for f in arquivos}
        if faltando:
            sys.exit("Arquivos nao encontrados na entrada: " + ", ".join(sorted(faltando)))
    if args.limite:
        arquivos = arquivos[:args.limite]

    import PIL
    relatorio = {"compressor": VERSAO, "pillow": PIL.__version__, "psnr_alvo": args.psnr,
                 "qualidade_faixa": [args.qmin, args.qmax], "progressivo": args.progressivo, "fotos": []}
    for f in arquivos:
        t0 = time.perf_counter()
        try:
            linha = processar(f, saida / f.name, args)
        except Exception as exc:  # registra e segue para a proxima
            linha = {"arquivo": f.name, "status": f"erro: {exc}"}
        linha["tempo_s"] = round(time.perf_counter() - t0, 2)
        relatorio["fotos"].append(linha)
        print(f"{f.name}: {linha['status']}", file=sys.stderr)

    texto = json.dumps(relatorio, ensure_ascii=False, indent=2)
    if args.relatorio:
        with open(args.relatorio, "x", encoding="utf-8") as r:
            r.write(texto + "\n")
    print(texto)


if __name__ == "__main__":
    main()
