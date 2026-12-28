r"""Interface grafica do Campinha Minify (v0.2) -- compressor de JPEG independente.

Reusa o motor em ..\compressor_jpeg.py (pasta pai) por import, sem copiar
codigo: usa diretamente compressor_jpeg.processar/comprimir/transplantar_
metadados. Qualidade entre 60 e 95 (ou 35-90 no nivel "Bem compactado"),
sem progressivo -- ver NIVEIS.

Tela unica (sem abas): zona de arrastar em destaque, "Compressão" e "Salvar
em" lado a lado, resultado com destaque de reducao + acumulados de sessao e
historico (historico persistido em %LOCALAPPDATA%\CampinhaMinify\historico.json),
e um painel de "Detalhes tecnicos" recolhido por padrao (PSNR/qualidade e o
log por arquivo). PSNR nao aparece na tela principal.

Selecao: arrastar uma ou mais pastas/fotos JPEG do Explorador (so seleciona; a
compressao comeca ao clicar em Comprimir), colar um caminho de pasta, ou usar
"Procurar...". Cada arrastar/colar/Procurar SOMA a selecao atual (ex.: pasta
"Alta" e depois "Baixa" do mesmo trabalho) -- so depois de clicar Comprimir a
proxima adicao comeca um lote novo; "Limpar seleção" zera na hora. A zona de
arrastar mostra o nome da pasta de origem e a quantidade de fotos -- o campo de
colar caminho nao duplica essa informacao (fica vazio/placeholder depois de usado).

Arquivos ja comprimidos pelo Minify (mesmo com outro nome, ex. export em Alta e
Baixa) carregam uma marca interna (segmento COM no JPEG, invisivel) e sao
pulados automaticamente se arrastados de novo -- ver motor.tem_marca/
adicionar_marca em compressor_jpeg.py. So vale para o que for comprimido a
partir desta versao; fotos de antes nao tem a marca.

Busca de JPEGs: entra em qualquer nivel de subpasta (ex.: pasta do dia com os
RAW na raiz e os JPEGs numa subpasta "Alta"/"Baixa") -- ver _listar_jpegs. So
nao entra de novo numa pasta "Comprimidas" que o proprio Minify tenha criado.

Nivel de compressao: "Media" (padrao) ou "Bem compactado" (arquivos bem
menores, com aviso de possivel perda de nitidez) -- ver NIVEIS.

Salvar em: subpasta "Comprimidas" dentro de cada pasta de origem (padrao),
outra pasta escolhida, ou substituir os originais (com validacao e troca
atomica — ver _comprimir_substituindo — e confirmacao numa janela escura
propria, nao o messagebox do sistema).

Desempenho: cada foto e processada em um processo separado (ProcessPool
Executor, ate 8 nucleos) em vez de uma de cada vez; o optimize=True do JPEG
so roda na tentativa final vencedora -- ver compressor_jpeg.py.

Visual: paleta e tipografia do Campinha Studio (ver src/campinha/ui/theme.py
no projeto principal) como referencia de hierarquia/espaçamento/contraste,
reproduzido aqui em Tkinter puro — este app continua separado do Campinha
Studio, sem depender do PySide6 nem do seu codigo. Arrastar-e-soltar usa a
biblioteca windnd (hook leve via ctypes do WM_DROPFILES do Windows; instalada
numa venv propria em v0.2/.venv, isolada do Python do sistema e do projeto
principal — tkinterdnd2 foi testado antes mas trava ao iniciar neste
ambiente, por isso a troca).

Multiplataforma: windnd, os.startfile e o icone .ico sao especificos do
Windows e ficam isolados atras de checagem de sys.platform (ver `windnd`,
`_abrir_no_explorador`, `_aplicar_icone`) -- em outro sistema o app roda
normal, so sem arrastar-e-soltar (selecao por "Colar caminho"/"Procurar..."
continua igual). O motor (compressor_jpeg.py) e so Python + Pillow, sem
nenhuma parte especifica de plataforma. Para gerar um app de macOS, o
PyInstaller precisa rodar DENTRO de um Mac (ou CI com runner macOS) -- nao
ha build cruzado a partir do Windows; la o `--icon` do PyInstaller usa um
`.icns` em vez do `.ico`.
"""
import json
import multiprocessing
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from uuid import uuid4

# Empacotado (PyInstaller, --onefile): os dados ficam extraidos em sys._MEIPASS
# e compressor_jpeg.py (motor) e Pillow/windnd ja vem embutidos no build, sem
# precisar da venv nem do sys.path.insert da pasta pai. Rodando do codigo-fonte
# (modo normal, nao empacotado): Pillow/windnd ficam isolados em v0.2/.venv, e o
# motor e importado direto da pasta pai (..\compressor_jpeg.py), sem copia-lo.
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys._MEIPASS)
else:
    BASE_DIR = Path(__file__).resolve().parent
    _venv_site = next((BASE_DIR / ".venv" / "Lib").glob("site-packages"), None)
    if _venv_site and str(_venv_site) not in sys.path:
        sys.path.insert(0, str(_venv_site))
    _pasta_pai = str(BASE_DIR.parent)
    if _pasta_pai not in sys.path:
        sys.path.insert(0, _pasta_pai)

# windnd (arrastar-e-soltar) e so Windows (hook ctypes do WM_DROPFILES). Em
# outro sistema o app continua funcionando normalmente, so sem arrastar --
# selecionar por "Colar caminho"/"Procurar..." continua igual.
if sys.platform == "win32":
    import windnd  # noqa: E402
else:
    windnd = None
from PIL import Image  # noqa: E402
import compressor_jpeg as motor  # noqa: E402

EXTENSOES = motor.EXTENSOES
ICONE_ICO = BASE_DIR / "compressor_icon.ico"  # Windows
ICONE_PNG = BASE_DIR / "compressor_icon.png"  # macOS/Linux (tk.PhotoImage le PNG)
APP_VERSAO = "0.5.0"


def _pasta_dados() -> Path:
    """Pasta de dados do app (historico), por sistema -- so muda a raiz."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA", str(Path.home()))
    elif sys.platform == "darwin":
        base = str(Path.home() / "Library" / "Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share"))
    return Path(base) / "CampinhaMinify"


HISTORICO_PATH = _pasta_dados() / "historico.json"
PLACEHOLDER_CAMINHO = "Colar caminho da pasta"


def _aplicar_icone(janela):
    """Icone da janela: .ico no Windows, .png (tk.PhotoImage) em outros sistemas.
    Guarda a referencia da imagem na propria janela (Tk descarta PhotoImage sem dono)."""
    try:
        if sys.platform == "win32" and ICONE_ICO.exists():
            janela.iconbitmap(default=str(ICONE_ICO))
        elif ICONE_PNG.exists():
            janela._icone_imagem = tk.PhotoImage(file=str(ICONE_PNG))
            janela.iconphoto(True, janela._icone_imagem)
    except tk.TclError:
        pass


def _abrir_no_explorador(pasta: Path):
    """Abre uma pasta no gerenciador de arquivos do sistema (Explorador/Finder/etc.)."""
    try:
        if sys.platform == "win32":
            os.startfile(pasta)  # noqa: S606 — caminho local escolhido pelo usuario
        elif sys.platform == "darwin":
            subprocess.run(["open", str(pasta)], check=False)
        else:
            subprocess.run(["xdg-open", str(pasta)], check=False)
    except OSError:
        pass

# ---------------------------------------------------------------- paleta (igual a campinha/ui/theme.py)
BG = "#101012"
BG2 = "#19191c"
BG3 = "#232326"
BG4 = "#2b2b2f"
LINE = "#303035"
FG = "#f2f2f2"
FG2 = "#a1a1aa"
FG3 = "#6b6b70"
WARN = "#e2823c"
OK = "#4cc38a"
ACCENT = "#eabf45"
ACCENT_HOVER = "#eecb66"
ACCENT_DIM = "#7a7047"
ACCENT_FG = "#0b0b10"
FONTE = "Segoe UI"


class Args:
    def __init__(self, psnr=40.0, qmin=60, qmax=95, progressivo=False):
        self.psnr = psnr
        self.qmin = qmin
        self.qmax = qmax
        self.progressivo = progressivo


# Niveis de compressao: so mudam o alvo de PSNR (e o piso de qualidade qmin) -- a
# logica de busca e a mesma. "Media" preserva o comportamento padrao de sempre.
NIVEIS = {
    "media": {
        "rotulo": "Média (recomendado)",
        "psnr": 40.0, "qmin": 60, "qmax": 95,
        "aviso": "",
    },
    "forte": {
        "rotulo": "Bem compactado",
        "psnr": 33.0, "qmin": 35, "qmax": 90,
        "aviso": "Pode suavizar grão e detalhes finos.",
    },
}
ROTULOS_NIVEL = [cfg["rotulo"] for cfg in NIVEIS.values()]
NIVEL_POR_ROTULO = {cfg["rotulo"]: chave for chave, cfg in NIVEIS.items()}

ROTULOS_MODO = ["Subpasta Comprimidas", "Outra pasta…", "Substituir originais"]
MODO_POR_ROTULO = {
    "Subpasta Comprimidas": "comprimidas",
    "Outra pasta…": "outra",
    "Substituir originais": "substituir",
}


def _carregar_historico() -> dict:
    try:
        dados = json.loads(HISTORICO_PATH.read_text(encoding="utf-8"))
        return {
            "fotos": int(dados.get("fotos", 0)),
            "antes": int(dados.get("antes", 0)),
            "depois": int(dados.get("depois", 0)),
        }
    except (OSError, ValueError, json.JSONDecodeError):
        return {"fotos": 0, "antes": 0, "depois": 0}


def _salvar_historico(historico: dict) -> None:
    try:
        HISTORICO_PATH.parent.mkdir(parents=True, exist_ok=True)
        HISTORICO_PATH.write_text(json.dumps(historico, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _resumo_acumulado(d: dict) -> str:
    if not d["fotos"]:
        return "—"
    pct = round(100 * (1 - d["depois"] / d["antes"])) if d["antes"] else 0
    mb = (d["antes"] - d["depois"]) / (1024 * 1024)
    plural = "s" if d["fotos"] != 1 else ""
    return f"{d['fotos']} foto{plural} · -{pct}% · {mb:.0f} MB"


def _titulo_escuro(janela):
    """Barra de titulo escura no Windows 11 (cosmetico; nao se aplica em outros sistemas)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        janela.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(janela.winfo_id())
        valor = ctypes.c_int(1)
        for atributo in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE: 20 (builds recentes) / 19 (antigas)
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, atributo, ctypes.byref(valor), ctypes.sizeof(valor)
            ) == 0:
                break
    except Exception:
        pass


def _listar_jpegs(pasta: Path):
    """Busca JPEGs em qualquer nivel dentro da pasta (ex.: RAW na raiz do dia e os
    JPEGs numa subpasta tipo "Alta"/"Baixa") -- so nao entra de novo numa pasta
    "Comprimidas" que o proprio Minify tenha criado antes."""
    encontrados = []
    for raiz, subpastas, arquivos in os.walk(pasta):
        subpastas[:] = [d for d in subpastas if d != "Comprimidas"]
        for nome in arquivos:
            f = Path(raiz) / nome
            if f.suffix.lower() in EXTENSOES:
                encontrados.append(f)
    return sorted(encontrados, key=lambda f: (str(f.parent).casefold(), f.name.casefold()))


def _comprimir_substituindo(origem: Path, args: Args) -> dict:
    """Mesmo motor de compressao, mas substitui o original no lugar: grava um
    temporario na propria pasta, valida (abre, dimensoes, metadados, tamanho
    menor e hash do original inalterado) e so entao troca atomicamente. Se
    qualquer verificacao falhar ou nao houver ganho, o original e preservado.
    """
    original = origem.read_bytes()
    h_antes = motor.sha256(original)
    _, dim_antes = motor.orientacao(original)
    linha = {"arquivo": origem.name, "bytes_antes": len(original)}
    if motor.tem_marca(original):
        linha["status"] = "pulado: ja comprimida pelo Minify"
        return linha
    try:
        (q, dados, py, prgb), sub, modo_img = motor.comprimir(original, args.psnr, args.qmin, args.qmax, args.progressivo)
        final, _ = motor.transplantar_metadados(original, dados)
    except Exception as exc:
        linha["status"] = f"erro: {exc}"
        return linha
    if len(final) >= len(original):
        linha["status"] = "sem ganho: preservado"
        return linha
    final = motor.adicionar_marca(final)

    temp = origem.with_name(f".{origem.stem}.tmp-{uuid4().hex[:8]}{origem.suffix}")
    try:
        with open(temp, "xb") as saida:
            saida.write(final)
        gravado = temp.read_bytes()
        with Image.open(temp) as im:
            im.load()  # garante que abre sem erro
        _, dim_depois = motor.orientacao(gravado)
        meta_o = motor.metadados_por_tipo(original)
        meta_d = motor.metadados_por_tipo(gravado)
        ok = (
            dim_antes == dim_depois
            and all(t in meta_d for t in meta_o)
            and len(gravado) < len(original)
            and motor.sha256(origem.read_bytes()) == h_antes
        )
        if not ok:
            raise ValueError("validacao falhou (dimensoes, metadados ou tamanho)")
        temp.replace(origem)  # troca atomica: so depois disso o original muda
        linha.update(
            status="gravado", qualidade=q, bytes_depois=len(gravado),
            reducao_pct=round(100 * (1 - len(gravado) / len(original)), 1),
        )
    except Exception as exc:
        linha["status"] = f"erro: {exc}"
    finally:
        if temp.exists():
            try:
                temp.unlink()
            except OSError:
                pass
    return linha


def _processar_tarefa(item):
    """Roda em processo separado (ProcessPoolExecutor) -- por isso fica no nivel do
    modulo (precisa ser "picklable") em vez de metodo da janela. Uma foto por chamada.
    """
    modo, caminho_str, destino_str, psnr, qmin, qmax, progressivo = item
    f = Path(caminho_str)
    args = Args(psnr, qmin, qmax, progressivo)
    t0 = time.perf_counter()
    pasta_resultado = None
    try:
        if modo in ("comprimidas", "outra"):
            pasta_dest = Path(destino_str)
            if modo == "comprimidas":
                pasta_dest.mkdir(exist_ok=True)
            linha = motor.processar(f, pasta_dest / f.name, args)
            pasta_resultado = str(pasta_dest)
        else:
            linha = _comprimir_substituindo(f, args)
            pasta_resultado = str(f.parent)
    except Exception as exc:
        linha = {"arquivo": f.name, "status": f"erro: {exc}"}
        pasta_resultado = None
    linha["tempo_s"] = round(time.perf_counter() - t0, 2)
    return linha, pasta_resultado


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Campinha Minify")
        self.configure(bg=BG)
        self.resizable(False, False)
        _aplicar_icone(self)
        self.fila = queue.Queue()
        self.rodando = False
        self.selecao: list[Path] = []
        self._selecao_commitada = False  # True depois de iniciar um lote: a proxima adicao comeca vazia
        self.pasta_outra: Path | None = None
        self.resultados_pastas: set[Path] = set()
        self._nivel_atual = "media"
        self._detalhes_abertos = False
        self.sessao = {"fotos": 0, "antes": 0, "depois": 0}
        self.historico = _carregar_historico()
        self._estilo()
        self._montar()
        self._atualizar_nivel()
        _titulo_escuro(self)
        self.after(100, self._drenar_fila)

    # ------------------------------------------------------------ estilo (ttk.Style, tema "clam" customizado)
    def _estilo(self):
        s = ttk.Style(self)
        s.theme_use("clam")

        s.configure("TFrame", background=BG)
        s.configure("TLabel", background=BG, foreground=FG, font=(FONTE, 9))
        s.configure("Titulo.TLabel", background=BG, foreground=FG, font=(FONTE, 15, "bold"))
        s.configure("Subtitulo.TLabel", background=BG, foreground=FG2, font=(FONTE, 9))
        s.configure("Secao.TLabel", background=BG, foreground=FG3, font=(FONTE, 8, "bold"))
        s.configure("Muted.TLabel", background=BG, foreground=FG2, font=(FONTE, 9))
        s.configure("Aviso.TLabel", background=BG, foreground=WARN, font=(FONTE, 9))
        s.configure("Rodape.TLabel", background=BG, foreground=FG3, font=(FONTE, 8))
        s.configure("Destaque.TLabel", background=BG, foreground=OK, font=(FONTE, 16, "bold"))
        s.configure("Perigo.TButton", foreground=WARN, font=(FONTE, 9, "bold"))
        s.map("Perigo.TButton", background=[("active", BG4)])
        s.configure("Link.TButton", background=BG, foreground=FG2, borderwidth=0,
                    focusthickness=0, padding=(0, 4), font=(FONTE, 8))
        s.map("Link.TButton", background=[("active", BG)], foreground=[("active", FG)])

        s.configure("TSeparator", background=LINE)

        s.configure("TEntry", fieldbackground=BG2, foreground=FG, insertcolor=FG,
                    bordercolor=LINE, lightcolor=BG2, darkcolor=BG2, borderwidth=1, padding=6)
        s.map("TEntry", bordercolor=[("focus", FG3)])

        s.configure("TCombobox", fieldbackground=BG2, background=BG3, foreground=FG,
                    bordercolor=LINE, arrowcolor=FG2, lightcolor=BG2, darkcolor=BG2, padding=6)
        s.map("TCombobox", fieldbackground=[("readonly", BG2)], foreground=[("readonly", FG)],
              bordercolor=[("focus", FG3)])
        self.option_add("*TCombobox*Listbox.background", BG2)
        self.option_add("*TCombobox*Listbox.foreground", FG)
        self.option_add("*TCombobox*Listbox.selectBackground", BG4)
        self.option_add("*TCombobox*Listbox.selectForeground", FG)
        self.option_add("*TCombobox*Listbox.font", (FONTE, 9))

        s.configure("TButton", background=BG3, foreground=FG, bordercolor=LINE,
                    lightcolor=BG3, darkcolor=BG3, borderwidth=1, focusthickness=0, padding=(10, 6))
        s.map("TButton", background=[("active", BG4)], foreground=[("disabled", FG3)])

        s.configure("Primary.TButton", background=ACCENT, foreground=ACCENT_FG,
                    bordercolor=ACCENT, lightcolor=ACCENT, darkcolor=ACCENT,
                    font=(FONTE, 11, "bold"), padding=(14, 12))
        s.map("Primary.TButton",
              background=[("disabled", ACCENT_DIM), ("active", ACCENT_HOVER)],
              foreground=[("disabled", FG2)])

        s.configure("Accent.Horizontal.TProgressbar", background=ACCENT, troughcolor=BG3,
                    bordercolor=BG3, lightcolor=ACCENT, darkcolor=ACCENT, thickness=8)

    def _montar(self):
        raiz = ttk.Frame(self, padding=18)
        raiz.grid(sticky="nsew")
        raiz.columnconfigure(0, weight=1)
        linha = 0

        def prox():
            nonlocal linha
            linha += 1
            return linha

        ttk.Label(raiz, text="Campinha Minify", style="Titulo.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(raiz, text="Reencoda preservando a qualidade visual.",
                  style="Subtitulo.TLabel").grid(row=prox(), column=0, sticky="w", pady=(2, 12))

        # ------------------------------------------------------- zona de arrastar (elemento principal)
        self.zona = tk.Frame(raiz, bg=BG2, highlightthickness=1, highlightbackground=LINE, highlightcolor=LINE)
        self.zona.grid(row=prox(), column=0, sticky="ew")
        self.zona.columnconfigure(0, weight=1)
        if windnd is not None:
            windnd.hook_dropfiles(self, func=self._ao_soltar, force_unicode=True)

        self.zona_titulo = tk.Label(self.zona, bg=BG2, fg=FG2, font=(FONTE, 12))
        self.zona_titulo.grid(row=0, column=0, pady=(24, 3))
        self.zona_sub = tk.Label(self.zona, bg=BG2, fg=FG3, font=(FONTE, 9))
        self.zona_sub.grid(row=1, column=0, pady=(0, 24))

        self.btn_limpar_selecao = ttk.Button(raiz, text="Limpar seleção ×", style="Link.TButton",
                                              command=self._limpar_selecao)
        self.btn_limpar_selecao.grid(row=prox(), column=0, sticky="e", pady=(2, 0))
        self.btn_limpar_selecao.grid_remove()

        # ------------------------------------------------------- caminho compacto (colar + procurar)
        linha_caminho = ttk.Frame(raiz)
        linha_caminho.grid(row=prox(), column=0, sticky="ew", pady=(10, 14))
        linha_caminho.columnconfigure(0, weight=1)
        self.var_caminho = tk.StringVar()
        self._entrada_caminho = ttk.Entry(linha_caminho, textvariable=self.var_caminho, width=36)
        self._entrada_caminho.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self._entrada_caminho.bind("<Return>", lambda e: self._usar_caminho_colado())
        self._entrada_caminho.bind("<FocusIn>", self._ao_focar_caminho)
        self._entrada_caminho.bind("<FocusOut>", self._ao_desfocar_caminho)
        ttk.Button(linha_caminho, text="Procurar...", command=self._escolher_pasta).grid(row=0, column=1)
        self._resetar_entry_caminho()

        ttk.Separator(raiz, orient="horizontal").grid(row=prox(), column=0, sticky="ew", pady=(0, 14))

        # ------------------------------------------------------- compressao + salvar em (mesma linha)
        opcoes = ttk.Frame(raiz)
        opcoes.grid(row=prox(), column=0, sticky="ew")
        opcoes.columnconfigure((0, 1), weight=1, uniform="opcoes")

        col_nivel = ttk.Frame(opcoes)
        col_nivel.grid(row=0, column=0, sticky="new", padx=(0, 8))
        col_nivel.columnconfigure(0, weight=1)
        ttk.Label(col_nivel, text="COMPRESSÃO", style="Secao.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 4))
        self.var_nivel = tk.StringVar(value=ROTULOS_NIVEL[0])
        combo_nivel = ttk.Combobox(col_nivel, textvariable=self.var_nivel, state="readonly",
                                    values=ROTULOS_NIVEL, width=17)
        combo_nivel.grid(row=1, column=0, sticky="ew")
        combo_nivel.bind("<<ComboboxSelected>>", lambda e: self._atualizar_nivel())

        col_destino = ttk.Frame(opcoes)
        col_destino.grid(row=0, column=1, sticky="new", padx=(8, 0))
        col_destino.columnconfigure(0, weight=1)
        ttk.Label(col_destino, text="SALVAR EM", style="Secao.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 4))
        linha_destino = ttk.Frame(col_destino)
        linha_destino.grid(row=1, column=0, sticky="ew")
        linha_destino.columnconfigure(0, weight=1)
        self.var_modo_rotulo = tk.StringVar(value=ROTULOS_MODO[0])
        combo_destino = ttk.Combobox(linha_destino, textvariable=self.var_modo_rotulo, state="readonly",
                                      values=ROTULOS_MODO, width=15)
        combo_destino.grid(row=0, column=0, sticky="ew")
        combo_destino.bind("<<ComboboxSelected>>", self._ao_mudar_modo)
        self.btn_escolher_destino = ttk.Button(linha_destino, text="Escolher...", command=self._escolher_pasta_destino)
        self.btn_escolher_destino.grid(row=0, column=1, padx=(6, 0))
        self.btn_escolher_destino.grid_remove()

        self.var_aviso_nivel = tk.StringVar(value="")
        ttk.Label(raiz, textvariable=self.var_aviso_nivel, style="Aviso.TLabel", wraplength=460).grid(
            row=prox(), column=0, sticky="w", pady=(8, 0))
        self.var_destino_info = tk.StringVar(value="")
        ttk.Label(raiz, textvariable=self.var_destino_info, style="Muted.TLabel", wraplength=460).grid(
            row=prox(), column=0, sticky="w", pady=(4, 0))

        # ------------------------------------------------------- comprimir
        self.btn_comprimir = ttk.Button(raiz, text="Comprimir", style="Primary.TButton", command=self._iniciar)
        self.btn_comprimir.grid(row=prox(), column=0, sticky="ew", pady=(16, 14))

        # ------------------------------------------------------- progresso
        progresso = ttk.Frame(raiz)
        progresso.grid(row=prox(), column=0, sticky="ew")
        progresso.columnconfigure(0, weight=1)
        self.barra = ttk.Progressbar(progresso, style="Accent.Horizontal.TProgressbar",
                                      orient="horizontal", mode="determinate", maximum=1, value=0)
        self.barra.grid(row=0, column=0, sticky="ew")
        self.var_status = tk.StringVar(value="Pronto.")
        ttk.Label(progresso, textvariable=self.var_status, style="Muted.TLabel").grid(
            row=1, column=0, sticky="w", pady=(6, 0))

        # ------------------------------------------------------- resultado (destaque + acumulados)
        self.painel_resultado = ttk.Frame(raiz)
        self.painel_resultado.grid(row=prox(), column=0, sticky="ew", pady=(14, 0))
        self.painel_resultado.columnconfigure(0, weight=1)

        self.var_resultado_destaque = tk.StringVar(value="")
        ttk.Label(self.painel_resultado, textvariable=self.var_resultado_destaque, style="Destaque.TLabel",
                  wraplength=460, justify="left").grid(row=0, column=0, sticky="w")
        self.var_resultado_detalhe = tk.StringVar(value="")
        ttk.Label(self.painel_resultado, textvariable=self.var_resultado_detalhe, style="Muted.TLabel").grid(
            row=1, column=0, sticky="w", pady=(2, 12))

        acumulados = ttk.Frame(self.painel_resultado)
        acumulados.grid(row=2, column=0, sticky="ew")
        acumulados.columnconfigure((0, 1), weight=1)
        ttk.Label(acumulados, text="SESSÃO", style="Secao.TLabel").grid(row=0, column=0, sticky="w")
        self.var_sessao = tk.StringVar(value="—")
        ttk.Label(acumulados, textvariable=self.var_sessao, style="Muted.TLabel").grid(row=1, column=0, sticky="w")
        ttk.Label(acumulados, text="HISTÓRICO", style="Secao.TLabel").grid(row=0, column=1, sticky="w")
        self.var_historico = tk.StringVar(value="—")
        ttk.Label(acumulados, textvariable=self.var_historico, style="Muted.TLabel").grid(row=1, column=1, sticky="w")

        rodape_saida = ttk.Frame(self.painel_resultado)
        rodape_saida.grid(row=3, column=0, sticky="ew", pady=(14, 0))
        rodape_saida.columnconfigure(0, weight=1)
        self.var_saida_final = tk.StringVar(value="")
        ttk.Label(rodape_saida, textvariable=self.var_saida_final, style="Muted.TLabel", wraplength=340).grid(
            row=0, column=0, sticky="w")
        self.btn_abrir_saida = ttk.Button(rodape_saida, text="Abrir pasta de saída", command=self._abrir_saida)
        self.btn_abrir_saida.grid(row=0, column=1, sticky="e")

        self.painel_resultado.grid_remove()  # so aparece depois da primeira compressao

        # ------------------------------------------------------- detalhes tecnicos (recolhivel)
        ttk.Separator(raiz, orient="horizontal").grid(row=prox(), column=0, sticky="ew", pady=(16, 4))
        self.var_toggle_detalhes = tk.StringVar(value="▸ Detalhes técnicos")
        ttk.Button(raiz, textvariable=self.var_toggle_detalhes, style="Link.TButton",
                   command=self._alternar_detalhes).grid(row=prox(), column=0, sticky="w")

        self.detalhes = ttk.Frame(raiz)
        self.detalhes.grid(row=prox(), column=0, sticky="ew", pady=(2, 0))
        self.detalhes.columnconfigure(0, weight=1)
        self.var_detalhes_params = tk.StringVar(value="")
        ttk.Label(self.detalhes, textvariable=self.var_detalhes_params, style="Muted.TLabel").grid(
            row=0, column=0, sticky="w", pady=(0, 6))
        self.log_texto = tk.Text(self.detalhes, height=6, bg=BG2, fg=FG2, font=("Consolas", 8),
                                  bd=0, highlightthickness=1, highlightbackground=LINE, wrap="none")
        self.log_texto.grid(row=1, column=0, sticky="ew")
        self.log_texto.configure(state="disabled")
        self.detalhes.grid_remove()

        ttk.Separator(raiz, orient="horizontal").grid(row=prox(), column=0, sticky="ew", pady=(16, 8))
        ttk.Label(raiz, text=f"Campinha Minify v{APP_VERSAO} · Criado por Henrique Campinha",
                  style="Rodape.TLabel").grid(row=prox(), column=0, sticky="w")

        self._atualizar_zona()
        self._atualizar_info_destino()

    # ------------------------------------------------------------ caminho (placeholder manual)
    def _resetar_entry_caminho(self):
        self.var_caminho.set(PLACEHOLDER_CAMINHO)
        self._entrada_caminho.configure(foreground=FG3)
        # Tira o foco do campo: sem isso, colar um segundo caminho sem clicar fora
        # antes gruda o texto novo no placeholder (o FocusIn so dispara numa
        # transicao de foco, e o campo nunca teria perdido o foco entre as duas colagens).
        self.focus_set()

    def _ao_focar_caminho(self, _event=None):
        if self.var_caminho.get() == PLACEHOLDER_CAMINHO:
            self.var_caminho.set("")
            self._entrada_caminho.configure(foreground=FG)

    def _ao_desfocar_caminho(self, _event=None):
        if not self.var_caminho.get().strip():
            self._resetar_entry_caminho()

    # ------------------------------------------------------------ selecao
    def _adicionar_a_selecao(self, novos: list[Path]):
        """Acumula: cada arrastar/colar/Procurar soma a seleção atual, ate o
        Comprimir ser clicado -- so entao a proxima adicao comeca uma seleção nova."""
        if self._selecao_commitada:
            self.selecao = []
            self._selecao_commitada = False
        vistos = set(self.selecao)
        for f in novos:
            if f not in vistos:
                vistos.add(f)
                self.selecao.append(f)
        self.selecao.sort(key=lambda f: (str(f.parent).casefold(), f.name.casefold()))

    def _limpar_selecao(self):
        if self.rodando:
            return
        self.selecao = []
        self._selecao_commitada = False
        self._atualizar_zona()
        self._atualizar_info_destino()

    def _ao_soltar(self, caminhos_soltos):
        if self.rodando:
            return
        caminhos = [Path(p) for p in caminhos_soltos]
        jpegs: list[Path] = []
        vistos = set()
        for c in caminhos:
            if c.is_dir():
                itens = _listar_jpegs(c)
            elif c.is_file() and c.suffix.lower() in EXTENSOES:
                itens = [c]
            else:
                continue
            for it in itens:
                if it not in vistos:
                    vistos.add(it)
                    jpegs.append(it)
        if not jpegs:
            messagebox.showinfo("Campinha Minify", "Nada foi solto que fosse uma pasta ou um JPEG.")
            return
        self._adicionar_a_selecao(jpegs)
        self._resetar_entry_caminho()
        self._atualizar_zona()
        self._atualizar_info_destino()

    def _usar_caminho_colado(self):
        texto = self.var_caminho.get().strip().strip('"')
        if not texto or texto == PLACEHOLDER_CAMINHO:
            return
        pasta = Path(texto).expanduser()
        if not pasta.is_dir():
            messagebox.showerror("Campinha Minify", "Esse caminho não é uma pasta existente.")
            return
        self._definir_selecao_por_pasta(pasta)
        self._resetar_entry_caminho()

    def _escolher_pasta(self):
        p = filedialog.askdirectory(title="Escolha a pasta de entrada (JPEGs)")
        if p:
            self._definir_selecao_por_pasta(Path(p))
            self._resetar_entry_caminho()

    def _definir_selecao_por_pasta(self, pasta: Path):
        jpegs = _listar_jpegs(pasta)
        if not jpegs:
            messagebox.showinfo("Campinha Minify", "Nenhum JPEG encontrado nessa pasta (nem nas subpastas).")
            return
        self._adicionar_a_selecao(jpegs)
        self._atualizar_zona()
        self._atualizar_info_destino()

    def _atualizar_zona(self):
        n = len(self.selecao)
        if n == 0:
            if windnd is not None:
                self.zona_titulo.configure(text="Arraste uma ou mais pastas ou fotos JPEG", font=(FONTE, 12), fg=FG2)
                self.zona_sub.configure(text="ou cole um caminho abaixo")
            else:
                self.zona_titulo.configure(text="Cole um caminho ou use Procurar...", font=(FONTE, 12), fg=FG2)
                self.zona_sub.configure(text="abaixo")
            self.btn_comprimir.configure(text="Comprimir")
            self.btn_limpar_selecao.grid_remove()
            return
        origens = sorted({f.parent for f in self.selecao})
        plural = "s" if n != 1 else ""
        if len(origens) == 1:
            nome = origens[0].name or str(origens[0])
            self.zona_titulo.configure(text=nome, font=(FONTE, 14, "bold"), fg=FG)
            self.zona_sub.configure(text=f"{n} foto{plural} · arraste mais para adicionar")
        else:
            self.zona_titulo.configure(text=f"{n} fotos selecionadas", font=(FONTE, 14, "bold"), fg=FG)
            self.zona_sub.configure(text=f"{len(origens)} pastas de origem · arraste mais para adicionar")
        self.btn_comprimir.configure(text=f"Comprimir {n} foto{plural}")
        self.btn_limpar_selecao.grid()

    def _atualizar_nivel(self):
        self._nivel_atual = NIVEL_POR_ROTULO[self.var_nivel.get()]
        cfg = NIVEIS[self._nivel_atual]
        self.var_aviso_nivel.set(cfg["aviso"])
        self.var_detalhes_params.set(f"PSNR alvo: {cfg['psnr']:.0f} dB · Qualidade entre {cfg['qmin']} e {cfg['qmax']}")

    def _modo(self) -> str:
        return MODO_POR_ROTULO[self.var_modo_rotulo.get()]

    def _ao_mudar_modo(self, _event=None):
        modo = self._modo()
        if modo == "outra":
            self.btn_escolher_destino.grid()
            if not self.pasta_outra:
                self._escolher_pasta_destino()
        else:
            self.btn_escolher_destino.grid_remove()
        self._atualizar_info_destino()

    def _escolher_pasta_destino(self):
        inicial = str(self.pasta_outra) if self.pasta_outra else (
            str(self.selecao[0].parent) if self.selecao else None)
        p = filedialog.askdirectory(title="Escolha a pasta de destino", initialdir=inicial)
        if p:
            self.pasta_outra = Path(p)
            self._atualizar_info_destino()

    def _atualizar_info_destino(self):
        modo = self._modo()
        n = len(self.selecao)
        if modo == "comprimidas":
            origens = sorted({f.parent for f in self.selecao})
            if not origens:
                texto = "→ subpasta “Comprimidas” dentro da pasta de origem"
            elif len(origens) == 1:
                texto = f"→ {origens[0] / 'Comprimidas'}"
            else:
                texto = f"→ subpasta “Comprimidas” em cada uma das {len(origens)} pastas de origem"
        elif modo == "outra":
            texto = f"→ {self.pasta_outra}" if self.pasta_outra else "→ escolha uma pasta de destino"
        else:
            texto = f"→ substituirá os {n} arquivo(s) originais (só se validados e menores)"
        self.var_destino_info.set(texto)

    def _alternar_detalhes(self):
        self._detalhes_abertos = not self._detalhes_abertos
        if self._detalhes_abertos:
            self.detalhes.grid()
            self.var_toggle_detalhes.set("▾ Detalhes técnicos")
        else:
            self.detalhes.grid_remove()
            self.var_toggle_detalhes.set("▸ Detalhes técnicos")

    def _confirmar_substituir(self, n: int, aviso_nivel: str) -> bool:
        """Janela escura propria (nao o messagebox branco do sistema) para a
        confirmacao de 'Substituir originais'. Cancelar comeca com o foco."""
        dialogo = tk.Toplevel(self)
        dialogo.withdraw()
        dialogo.title("Campinha Minify")
        dialogo.configure(bg=BG)
        dialogo.resizable(False, False)
        dialogo.transient(self)
        _aplicar_icone(dialogo)

        resultado = {"ok": False}

        frm = ttk.Frame(dialogo, padding=20)
        frm.grid()
        plural = "s" if n != 1 else ""
        ttk.Label(frm, text=f"Substituir {n} arquivo{plural} originais?",
                  style="Titulo.TLabel", wraplength=360, justify="left").grid(
            row=0, column=0, columnspan=2, sticky="w")
        corpo = ("Isso vai substituir os arquivos originais pela versão comprimida "
                 "(somente os que validarem e ficarem menores; os demais ficam intactos).")
        if aviso_nivel:
            corpo += f"\n\n⚠ {aviso_nivel}"
        ttk.Label(frm, text=corpo, style="Muted.TLabel", wraplength=360, justify="left").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(10, 20))

        def cancelar(_event=None):
            resultado["ok"] = False
            dialogo.destroy()

        def confirmar(_event=None):
            resultado["ok"] = True
            dialogo.destroy()

        btn_cancelar = ttk.Button(frm, text="Cancelar", command=cancelar)
        btn_cancelar.grid(row=2, column=0, sticky="w")
        btn_substituir = ttk.Button(frm, text="Substituir arquivos", style="Perigo.TButton", command=confirmar)
        btn_substituir.grid(row=2, column=1, sticky="e", padx=(10, 0))

        dialogo.protocol("WM_DELETE_WINDOW", cancelar)
        dialogo.bind("<Escape>", cancelar)
        dialogo.bind("<Return>", lambda e: dialogo.focus_get().invoke()
                     if hasattr(dialogo.focus_get(), "invoke") else None)

        dialogo.update_idletasks()
        x = self.winfo_rootx() + (self.winfo_width() - dialogo.winfo_width()) // 2
        y = self.winfo_rooty() + (self.winfo_height() - dialogo.winfo_height()) // 2
        dialogo.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        dialogo.deiconify()
        btn_cancelar.focus_set()
        dialogo.grab_set()

        self.wait_window(dialogo)
        return resultado["ok"]

    # ------------------------------------------------------------ acoes
    def _iniciar(self):
        if self.rodando:
            return
        if not self.selecao:
            messagebox.showinfo("Campinha Minify", "Arraste uma pasta/fotos ou cole um caminho antes de comprimir.")
            return
        modo = self._modo()
        if modo == "outra" and not self.pasta_outra:
            messagebox.showerror("Campinha Minify", "Escolha a pasta de destino antes de comprimir.")
            return

        n = len(self.selecao)
        nivel = self._nivel_atual
        self._atualizar_info_destino()
        if modo == "substituir":
            if not self._confirmar_substituir(n, NIVEIS[nivel]["aviso"]):
                return
        # "comprimidas"/"outra": destino ja esta na tela (var_destino_info), sem pop-up

        self._selecao_commitada = True
        self.rodando = True
        self.btn_comprimir.configure(state="disabled")
        self.painel_resultado.grid_remove()
        self.resultados_pastas = set()
        self.barra.configure(maximum=n, value=0)
        self.var_status.set(f"Comprimindo 0/{n}...")
        threading.Thread(target=self._trabalhar, args=(list(self.selecao), modo, nivel), daemon=True).start()

    def _trabalhar(self, arquivos, modo, nivel):
        cfg = NIVEIS[nivel]
        psnr, qmin, qmax = cfg["psnr"], cfg["qmin"], cfg["qmax"]
        tarefas = []
        for f in arquivos:
            if modo == "comprimidas":
                destino_str = str(f.parent / "Comprimidas")
            elif modo == "outra":
                destino_str = str(self.pasta_outra)
            else:
                destino_str = None
            tarefas.append((modo, str(f), destino_str, psnr, qmin, qmax, False))

        total = len(tarefas)
        relatorio = {"compressor": motor.VERSAO, "modo": modo, "nivel": nivel, "fotos": []}
        concluidos = 0
        # processos (nao threads): libjpeg/Pillow nao solta o GIL o bastante para
        # threads ajudarem; processos usam os varios nucleos de verdade.
        max_workers = max(1, min(os.cpu_count() or 4, 8, total))
        try:
            with ProcessPoolExecutor(max_workers=max_workers) as executor:
                futuros = {executor.submit(_processar_tarefa, t): t for t in tarefas}
                for futuro in as_completed(futuros):
                    _, caminho_str, _, _, _, _, _ = futuros[futuro]
                    try:
                        linha, pasta_resultado = futuro.result()
                    except Exception as exc:
                        linha = {"arquivo": Path(caminho_str).name, "status": f"erro: {exc}"}
                        pasta_resultado = None
                    concluidos += 1
                    relatorio["fotos"].append(linha)
                    if linha.get("status") == "gravado" and pasta_resultado:
                        self.resultados_pastas.add(Path(pasta_resultado))
                    self.fila.put(("progresso", concluidos, total, linha.get("arquivo", ""), linha.get("status", "")))
        except Exception as exc:
            self.fila.put(("erro_geral", str(exc)))
            return
        self.fila.put(("fim", relatorio))

    def _drenar_fila(self):
        try:
            while True:
                item = self.fila.get_nowait()
                if item[0] == "progresso":
                    _, i, total, nome, status = item
                    self.barra.configure(value=i)
                    self.var_status.set(f"Comprimindo {i}/{total}... ({nome})")
                elif item[0] == "fim":
                    self._finalizar(item[1])
                elif item[0] == "erro_geral":
                    self.rodando = False
                    self.btn_comprimir.configure(state="normal")
                    self.var_status.set("Erro.")
                    messagebox.showerror("Campinha Minify", f"Falha ao comprimir em paralelo:\n{item[1]}")
        except queue.Empty:
            pass
        self.after(100, self._drenar_fila)

    def _finalizar(self, relatorio):
        self.rodando = False
        self.btn_comprimir.configure(state="normal")
        self.var_status.set("Concluído.")
        fotos = relatorio["fotos"]
        gravados = [f for f in fotos if f["status"] == "gravado"]
        semganho = sum(1 for f in fotos if f["status"].startswith("sem ganho"))
        pulados = sum(1 for f in fotos if f["status"].startswith("pulado"))
        erros = sum(1 for f in fotos if f["status"].startswith("erro"))

        antes = sum(f.get("bytes_antes", 0) for f in gravados)
        depois = sum(f.get("bytes_depois", 0) for f in gravados)

        if gravados and antes:
            reducao_pct = round(100 * (1 - depois / antes))
            economia_mb = (antes - depois) / (1024 * 1024)
            self.var_resultado_destaque.set(f"-{reducao_pct}% · {economia_mb:.0f} MB economizados")
        else:
            self.var_resultado_destaque.set("Nenhum arquivo foi gravado")
        partes = [f"{len(gravados)} comprimida{'s' if len(gravados) != 1 else ''}"]
        if semganho:
            partes.append(f"{semganho} sem ganho")
        if pulados:
            partes.append(f"{pulados} repetida{'s' if pulados != 1 else ''}")
        if erros:
            partes.append(f"{erros} com erro")
        self.var_resultado_detalhe.set(" · ".join(partes))

        self.sessao["fotos"] += len(gravados)
        self.sessao["antes"] += antes
        self.sessao["depois"] += depois
        self.historico["fotos"] += len(gravados)
        self.historico["antes"] += antes
        self.historico["depois"] += depois
        _salvar_historico(self.historico)
        self.var_sessao.set(_resumo_acumulado(self.sessao))
        self.var_historico.set(_resumo_acumulado(self.historico))

        self.log_texto.configure(state="normal")
        self.log_texto.delete("1.0", "end")
        for f in fotos:
            self.log_texto.insert("end", f"{f.get('arquivo', '?')}: {f.get('status', '')} ({f.get('tempo_s', '?')}s)\n")
        self.log_texto.configure(state="disabled")

        pastas = sorted(self.resultados_pastas)
        if pastas:
            # Nao grava mais relatorio_compressor.json na pasta de saida: o resumo ja
            # fica na propria janela (destaque de reducao + "Detalhes tecnicos"), e um
            # arquivo .json desconhecido do lado das fotos deixava gente desconfiada.
            self.var_saida_final.set(f"Saída: {pastas[0]}" if len(pastas) == 1 else f"Saída: {len(pastas)} pastas")
            self.btn_abrir_saida.grid()
        else:
            self.var_saida_final.set("Nenhum arquivo foi gravado.")
            self.btn_abrir_saida.grid_remove()

        self.painel_resultado.grid()

    def _abrir_saida(self):
        for pasta in sorted(self.resultados_pastas):
            _abrir_no_explorador(pasta)


if __name__ == "__main__":
    multiprocessing.freeze_support()  # obrigatorio num .exe empacotado com ProcessPoolExecutor
    App().mainloop()
