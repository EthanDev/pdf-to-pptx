"""Deterministic bundled-font metrics and full editable TrueType embedding.

Only the explicit Poppins policy uses this module. No host font discovery.
Full raw sfnt data in PresentationML font parts, not Word's obfuscated fonts.
Google Slides ignores embedded fonts; use the exact service-supported family.
"""
import io
import re
import zipfile
from functools import lru_cache
from pathlib import Path

import uharfbuzz as hb
from fontTools.ttLib import TTFont
from lxml import etree as ET

ASSETS = Path(__file__).with_name('font_assets')
P = 'http://schemas.openxmlformats.org/presentationml/2006/main'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
PKG = 'http://schemas.openxmlformats.org/package/2006/relationships'
CT = 'http://schemas.openxmlformats.org/package/2006/content-types'


def set_typefaces(props, family):
    """No implicit theme fallback for Latin, East Asian, or complex-script runs."""
    from pptx.oxml.xmlchemy import OxmlElement
    from pptx.oxml.ns import qn
    for script in ('latin', 'ea', 'cs'):
        node = props.find(qn('a:' + script))
        if node is None:
            node = OxmlElement('a:' + script)
            # CT_TextCharacterProperties: font slots precede hyperlinks/extLst.
            successor = next((c for c in props if ET.QName(c).localname in ('hlinkClick', 'hlinkMouseOver', 'rtl', 'extLst')), None)
            if successor is None:
                props.append(node)
            else:
                props.insert(list(props).index(successor), node)
        node.set('typeface', family)
    props.set('lang', 'en-US')


def apply_text_alpha(run, alpha):
    """Preserve PDF text opacity (< 255) as OOXML <a:alpha> on srgbClr."""
    if alpha is None or not (0 <= alpha < 255):
        return
    from pptx.oxml.xmlchemy import OxmlElement
    from pptx.oxml.ns import qn
    rpr = run._r.get_or_add_rPr()
    fill = rpr.find(qn('a:solidFill'))
    if fill is None:
        return
    srgb = fill.find(qn('a:srgbClr'))
    if srgb is None:
        return
    node = srgb.find(qn('a:alpha'))
    if node is None:
        node = OxmlElement('a:alpha')
        srgb.append(node)
    node.set('val', str(round(alpha / 255 * 100000)))


def set_policy_theme(prs):
    """Set explicit font schemes/defaults only for the opted-in deck."""
    ns = {'a': 'http://schemas.openxmlformats.org/drawingml/2006/main'}
    for part in prs.part.package.iter_parts():
        if part.content_type == 'application/vnd.openxmlformats-officedocument.theme+xml':
            root = ET.fromstring(part.blob)
            for scheme in root.findall('.//a:fontScheme', ns):
                scheme.set('name', 'Poppins')
                for slot in ('majorFont', 'minorFont'):
                    for font in scheme.find('a:' + slot, ns):
                        font.set('typeface', 'Poppins')
            part._blob = ET.tostring(root, xml_declaration=True, encoding='UTF-8', standalone=True)
    for props in prs._element.findall('.//a:defRPr', ns):
        set_typefaces(props, 'Poppins')


def editable_embedding(fstype):
    """Installable or editable; reject restricted/preview and bitmap-only.

    No-subsetting (0x100) is allowed because we always embed the whole font.
    """
    return (fstype & 0xF) in (0, 8) and not fstype & 0x200


def face_for(family, bold=False):
    if family == 'Noto Sans Symbols':
        return ASSETS / 'NotoSansSymbols-Regular.ttf'
    if family == 'Noto Sans Symbols 2':
        return ASSETS / 'NotoSansSymbols2-Regular.ttf'
    stem = {'Poppins': 'poppins', 'IBM Plex Mono': 'plexmono'}[family]
    return ASSETS / f'{stem}-{700 if bold else 400}.ttf'


@lru_cache(maxsize=4)
def _metrics(path):
    data = path.read_bytes()
    with TTFont(io.BytesIO(data)) as font:
        if 'fvar' in font or 'glyf' not in font:
            raise ValueError(f'{path.name}: a static TrueType font is required')
        if not editable_embedding(font['OS/2'].fsType):
            raise ValueError(f'{path.name}: fsType {font["OS/2"].fsType} forbids editable embedding')
        upem = font['head'].unitsPerEm
        # hhea metrics match the bundled faces' horizontal baseline system.
        ascent, descent = font['hhea'].ascent / upem, -font['hhea'].descent / upem
    face = hb.Face(data)
    shaper = hb.Font(face)
    shaper.scale = (upem, upem)
    return shaper, upem, ascent, descent


def measure(path, text, size):
    """Shaped advance plus actual ascender/descender in points (kerning on)."""
    font, upem, ascent, descent = _metrics(path)
    buf = hb.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    hb.shape(font, buf)
    if any(g.codepoint == 0 for g in buf.glyph_infos):
        raise ValueError(f'{path.name}: missing glyph in {text!r}')
    return sum(g.x_advance for g in buf.glyph_positions) * size / upem, ascent * size, descent * size


def ink_bounds(path, text, size, tracking=0):
    """Shaped glyph ink bounds; tracking is per source character in points."""
    font, upem, _, _ = _metrics(path)
    buf = hb.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    hb.shape(font, buf)
    x = 0
    boxes = []
    for glyph, pos in zip(buf.glyph_infos, buf.glyph_positions):
        ext = font.get_glyph_extents(glyph.codepoint)
        if ext and (ext.width or ext.height):
            left = x + pos.x_offset + ext.x_bearing + glyph.cluster * tracking * upem / size
            top = pos.y_offset + ext.y_bearing
            boxes.append((left, top + ext.height, left + ext.width, top))
        x += pos.x_advance
    if not boxes:
        return (0, 0, 0, 0)
    return tuple(v * size / upem for v in (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)))


def span_style(doc, sp):
    """PDF Type3 extraction loses weight; FontDescriptor retains it.

    Fallback for unknown descriptors: explicit span flags/name only, never
    guess bold from text size. 600–900 map to the supported Bold (700) face.
    Explicit non-bold names (Regular, Medium, Light, etc.) are not promoted
    to bold by a stray bold bit in flags.
    """
    name = sp['font']
    explicit_bold = bool(re.search('bold|black|heavy', name, re.I))
    explicit_nonbold = not explicit_bold and bool(re.search('regular|light|thin|book|medium', name, re.I))
    bold = explicit_bold or (bool(sp['flags'] & 16) and not explicit_nonbold)
    match = re.fullmatch(r'Type3 \((\d+) \d+ R\)', name)
    if match:
        kind, ref = doc.xref_get_key(int(match[1]), 'FontDescriptor')
        if kind == 'xref':
            kind, weight = doc.xref_get_key(int(ref.split()[0]), 'FontWeight')
            if kind in ('int', 'real'):
                bold = float(weight) >= 600
    mono = 'plexmono' in re.sub(r'[\s_-]', '', name).lower()
    return ('IBM Plex Mono' if mono else 'Poppins'), bold


def embed_fonts(data, faces):
    """Embed complete licensed bundled faces; return bytes and audit report."""
    with zipfile.ZipFile(io.BytesIO(data)) as zin:
        parts = {n: zin.read(n) for n in zin.namelist()}
    pres = ET.fromstring(parts['ppt/presentation.xml'])
    rels = ET.fromstring(parts['ppt/_rels/presentation.xml.rels'])
    types = ET.fromstring(parts['[Content_Types].xml'])
    if pres.find(f'{{{P}}}embeddedFontLst') is not None:
        raise ValueError('Refusing to replace existing embedded fonts')
    embedded = ET.Element(f'{{{P}}}embeddedFontLst')
    used_ids = {r.get('Id') for r in rels}
    entries, report = {}, []
    for index, (family, bold) in enumerate(sorted(faces), 1):
        path = face_for(family, bold)
        _metrics(path)  # validates static outlines and embedding permissions
        target = f'fonts/poppins-policy-{index}.fntdata'
        if f'ppt/{target}' in parts:
            raise ValueError('Font part already exists')
        rid = f'rIdBundledFont{index}'
        while rid in used_ids:
            rid += '_'
        used_ids.add(rid)
        parts[f'ppt/{target}'] = path.read_bytes()
        ET.SubElement(rels, f'{{{PKG}}}Relationship', Id=rid, Type=f'{R}/font', Target=target)
        if family not in entries:
            entries[family] = ET.SubElement(embedded, f'{{{P}}}embeddedFont')
            ET.SubElement(entries[family], f'{{{P}}}font', typeface=family)
        slot = 'bold' if bold else 'regular'
        ET.SubElement(entries[family], f'{{{P}}}{slot}', {f'{{{R}}}id': rid})
        report.append({'family': family, 'style': slot, 'file': path.name})
    # CT_Presentation ordering: notesSz, smartTags?, embeddedFontLst, custShowLst...
    successors = {'custShowLst', 'photoAlbum', 'custDataLst', 'kinsoku', 'defaultTextStyle', 'modifyVerifier', 'extLst'}
    at = next((i for i, child in enumerate(pres) if ET.QName(child).localname in successors), len(pres))
    pres.insert(at, embedded)
    pres.set('embedTrueTypeFonts', '1')
    pres.set('saveSubsetFonts', '0')  # full fonts: editability and fsType no-subsetting
    if not any(t.get('Extension') == 'fntdata' for t in types):
        types.insert(0, ET.Element(f'{{{CT}}}Default', Extension='fntdata', ContentType='application/x-fontdata'))
    for name, root in [('ppt/presentation.xml', pres), ('ppt/_rels/presentation.xml.rels', rels), ('[Content_Types].xml', types)]:
        parts[name] = ET.tostring(root, xml_declaration=True, encoding='UTF-8', standalone=True)
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as zout:
        for name, body in parts.items():
            zout.writestr(name, body)
    return out.getvalue(), {'embedded': report, 'missing': []}
