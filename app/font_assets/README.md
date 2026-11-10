# Bundled static fonts

Poppins 400/700 and IBM Plex Mono 400/700 were copied from the project's OFL font assets. Their licenses are included here.

Noto Sans Symbols 2 Regular comes from Google Fonts `ofl/notosanssymbols2/NotoSansSymbols2-Regular.ttf` with its OFL license.

Noto Sans Symbols Regular was instantiated at `wght=400` from Google Fonts `ofl/notosanssymbols/NotoSansSymbols[wght].ttf` using fontTools `instantiateVariableFont(..., updateFontNames=True)`. The shipped file has static TrueType outlines, no `fvar`, and editable embedding permission (`fsType=0`). Its OFL license is included. Upstream: https://github.com/google/fonts/tree/main/ofl/notosanssymbols

These are full fonts, not subsets. Noto families are explicit glyph fallback only; they do not replace normal Poppins text. Consumers must resolve family names themselves when ignoring embedded fonts.
