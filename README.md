# Campinha Minify

Compressor de JPEG independente — reencoda fotos mantendo a qualidade visual,
sem mexer nos arquivos originais (a não ser que você escolha "Substituir
originais", e mesmo assim só depois de validar o resultado).

Criado por Henrique Campinha.

## Estrutura

- `compressor_jpeg.py` — motor de compressão (busca binária de qualidade por PSNR).
- `app/compressor_jpeg_gui.py` — interface gráfica (Tkinter).
- `app/compressor_icon.ico` / `.png` — ícone do app.

## Build para Windows

Veja a pasta `v0.2` do projeto original (usa PyInstaller + `.ico`).

## Build para macOS

Automático via GitHub Actions (`.github/workflows/build-macos.yml`): a cada
`push` na branch `main` (ou rodando manualmente na aba *Actions*), o GitHub
builda o app num Mac de verdade e deixa o resultado pronto pra baixar em
*Actions → (a execução) → Artifacts → campinha-minify-macos*.
