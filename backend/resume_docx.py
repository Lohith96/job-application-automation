from __future__ import annotations

import hashlib
import io
import uuid
import zipfile
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from lxml import etree

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
XML_NS = "http://www.w3.org/XML/1998/namespace"
NSMAP = {"w": W_NS}

HEADINGS = {
    "PROFESSIONAL SUMMARY",
    "PROFESSIONAL EXPERIENCE",
    "EDUCATION",
    "TECHNICAL SKILLS",
    "SKILLS",
    "CERTIFICATIONS",
    "WORK EXPERIENCE",
    "EXPERIENCE",
}


def qn(tag: str) -> str:
    return f"{{{W_NS}}}{tag}"


def _local(el: etree._Element) -> str:
    return etree.QName(el).localname


@dataclass
class Slot:
    id: str
    kind: str
    para_index: int
    text: str
    label: str = ""
    prefix_run_count: int = 0


@dataclass
class ParsedResume:
    slots: list[Slot]
    paragraphs: list[dict[str, Any]]
    full_text: str
    contact_text: str = ""
    name: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def slot_map(self) -> dict[str, Slot]:
        return {s.id: s for s in self.slots}

    def payload_slots(self) -> dict[str, Any]:
        summary = next((s.text for s in self.slots if s.kind == "summary"), "")
        return {
            "summary": summary,
            "bullets": [
                {"id": s.id, "text": s.text} for s in self.slots if s.kind == "bullet"
            ],
            "skills": [
                {"id": s.id, "label": s.label, "text": s.text}
                for s in self.slots
                if s.kind == "skill"
            ],
        }


def _read_document_xml(docx_path: Path) -> tuple[bytes, etree._Element]:
    with zipfile.ZipFile(docx_path) as zf:
        xml = zf.read("word/document.xml")
    parser = etree.XMLParser(remove_blank_text=False)
    root = etree.fromstring(xml, parser)
    return xml, root


def paragraph_text(paragraph: etree._Element) -> str:
    parts: list[str] = []
    for node in paragraph.xpath(".//w:t", namespaces=NSMAP):
        parts.append(node.text or "")
    return "".join(parts)


def _run_text(run: etree._Element) -> str:
    return "".join((t.text or "") for t in run.findall("w:t", NSMAP))


def _is_bold(run: etree._Element) -> bool:
    rpr = run.find("w:rPr", NSMAP)
    if rpr is None:
        return False
    bold = rpr.find("w:b", NSMAP)
    if bold is None:
        return False
    val = bold.get(qn("val"))
    return val not in {"0", "false", "off"}


def _direct_runs(paragraph: etree._Element) -> list[etree._Element]:
    runs: list[etree._Element] = []
    for child in paragraph:
        if _local(child) == "r":
            runs.append(child)
        elif _local(child) == "hyperlink":
            runs.extend(child.findall("w:r", NSMAP))
    return runs


def _has_numbering(paragraph: etree._Element) -> bool:
    ppr = paragraph.find("w:pPr", NSMAP)
    if ppr is None:
        return False
    return ppr.find("w:numPr", NSMAP) is not None


def _skill_prefix_run_count(paragraph: etree._Element) -> tuple[int, str, str]:
    runs = [r for r in _direct_runs(paragraph) if r.find("w:t", NSMAP) is not None]
    if not runs:
        text = paragraph_text(paragraph)
        if ":" in text:
            label, _, rest = text.partition(":")
            return 0, label.strip() + ":", rest.strip()
        return 0, "", text
    prefix = 0
    label_parts: list[str] = []
    for run in runs:
        text = _run_text(run)
        if _is_bold(run) or (prefix == 0 and ":" in text):
            prefix += 1
            label_parts.append(text)
            if ":" in text:
                break
        else:
            break
    if prefix == 0:
        text = paragraph_text(paragraph)
        if ":" in text:
            label, _, rest = text.partition(":")
            return 0, label.strip() + ":", rest.strip()
        return 0, "", text
    label = "".join(label_parts).strip()
    full = paragraph_text(paragraph)
    rest = full[len("".join(label_parts)) :].strip() if full.startswith("".join(label_parts)) else full
    if rest.startswith(":"):
        rest = rest[1:].strip()
    return prefix, label, rest


def parse_resume(docx_path: Path | str) -> ParsedResume:
    path = Path(docx_path)
    _, root = _read_document_xml(path)
    body = root.find("w:body", NSMAP)
    if body is None:
        raise ValueError("Resume is missing word/document.xml body")
    paragraphs = body.findall("w:p", NSMAP)
    slots: list[Slot] = []
    preview: list[dict[str, Any]] = []
    section = "header"
    name = ""
    contact = ""
    texts: list[str] = []

    for idx, para in enumerate(paragraphs):
        text = paragraph_text(para).strip()
        texts.append(text)
        kind = "other"
        upper = text.upper()
        if idx == 0 and text:
            name = text
            kind = "name"
        elif section == "header" and text and upper not in HEADINGS:
            contact = (contact + " " + text).strip()
            kind = "contact"
        if upper in HEADINGS:
            section = upper
            kind = "heading"
        elif section == "PROFESSIONAL SUMMARY" and text:
            kind = "summary"
            slots.append(Slot(id="summary", kind="summary", para_index=idx, text=text))
        elif _has_numbering(para) and text:
            kind = "bullet"
            slots.append(
                Slot(id=f"bullet_{idx}", kind="bullet", para_index=idx, text=text)
            )
        elif section in {"TECHNICAL SKILLS", "SKILLS"} and text:
            prefix, label, rest = _skill_prefix_run_count(para)
            kind = "skill"
            slots.append(
                Slot(
                    id=f"skill_{idx}",
                    kind="skill",
                    para_index=idx,
                    text=rest or text,
                    label=label,
                    prefix_run_count=prefix,
                )
            )
        preview.append(
            {
                "index": idx,
                "kind": kind,
                "text": paragraph_text(para),
                "slot_id": next((s.id for s in slots if s.para_index == idx), None),
            }
        )

    return ParsedResume(
        slots=slots,
        paragraphs=preview,
        full_text="\n".join(t for t in texts if t),
        contact_text=contact,
        name=name,
    )


def _ensure_text_node(run: etree._Element) -> etree._Element:
    nodes = run.findall("w:t", NSMAP)
    if nodes:
        return nodes[0]
    node = etree.SubElement(run, qn("t"))
    return node


def _set_text_node(node: etree._Element, value: str) -> None:
    node.text = value
    needs_preserve = bool(value) and (value[:1].isspace() or value[-1:].isspace())
    if needs_preserve:
        node.set(f"{{{XML_NS}}}space", "preserve")


def _replace_runs_text(
    paragraph: etree._Element, new_text: str, prefix_run_count: int = 0
) -> None:
    runs = [r for r in _direct_runs(paragraph) if r.findall("w:t", NSMAP) or True]
    text_runs = [r for r in _direct_runs(paragraph) if r.find("w:t", NSMAP) is not None]
    if not text_runs:
        # Create nothing new if the paragraph had no text runs; skip rather than alter structure.
        if not _direct_runs(paragraph):
            return
        run = _direct_runs(paragraph)[0]
        node = _ensure_text_node(run)
        _set_text_node(node, new_text)
        return

    editable = text_runs[prefix_run_count:] or text_runs[-1:]
    # Keep the first editable run as the replacement host so label/body order stays stable.
    # Remaining runs keep their rPr but carry empty text.
    target = editable[0]
    for run in editable:
        nodes = run.findall("w:t", NSMAP)
        if run is target:
            if not nodes:
                nodes = [_ensure_text_node(run)]
            _set_text_node(nodes[0], new_text)
            for extra in nodes[1:]:
                extra.text = None
        else:
            for node in nodes:
                node.text = None


def _write_document_xml(source_docx: Path, dest_docx: Path, new_xml: bytes, zin: zipfile.ZipFile) -> None:
    dest_docx.parent.mkdir(parents=True, exist_ok=True)
    target = dest_docx
    tmp_path = None
    if source_docx.resolve() == dest_docx.resolve():
        tmp_path = dest_docx.with_name(f"{dest_docx.stem}.{uuid.uuid4().hex}.tmp.docx")
        target = tmp_path
    with zipfile.ZipFile(target, "w") as zout:
        for item in zin.infolist():
            data = new_xml if item.filename == "word/document.xml" else zin.read(item.filename)
            zout.writestr(item, data)
    if tmp_path is not None:
        tmp_path.replace(dest_docx)


def apply_slot_replacements(
    source_docx: Path | str,
    dest_docx: Path | str,
    replacements: dict[str, str],
) -> ParsedResume:
    src = Path(source_docx)
    dest = Path(dest_docx)
    parsed = parse_resume(src)
    slot_map = parsed.slot_map()

    with zipfile.ZipFile(src) as zin:
        xml = zin.read("word/document.xml")
        parser = etree.XMLParser(remove_blank_text=False)
        root = etree.fromstring(xml, parser)
        body = root.find("w:body", NSMAP)
        paragraphs = body.findall("w:p", NSMAP)

        for slot_id, new_text in replacements.items():
            slot = slot_map.get(slot_id)
            if slot is None:
                continue
            if new_text is None:
                continue
            text = str(new_text).strip()
            if not text:
                continue
            if slot.kind == "skill":
                current = slot.text.strip()
            else:
                current = slot.text.strip()
            incoming = text
            if slot.kind == "skill" and slot.label and incoming.lower().startswith(slot.label.lower()):
                incoming = incoming[len(slot.label) :].lstrip(" :")
            if incoming == current:
                continue
            para = paragraphs[slot.para_index]
            if slot.kind == "skill":
                value = text
                if slot.label and value.lower().startswith(slot.label.lower()):
                    value = value[len(slot.label) :].lstrip(" :")
                if slot.prefix_run_count:
                    # Keep a leading space after the bold label, matching typical resume style.
                    if value and not value.startswith(" "):
                        value = " " + value
                    _replace_runs_text(para, value, prefix_run_count=slot.prefix_run_count)
                else:
                    label = slot.label or ""
                    combined = f"{label} {value}".strip() if label else value
                    _replace_runs_text(para, combined, prefix_run_count=0)
            else:
                _replace_runs_text(para, text, prefix_run_count=0)

        new_xml = etree.tostring(
            root,
            xml_declaration=True,
            encoding="UTF-8",
            standalone=True,
        )
        _write_document_xml(src, dest, new_xml, zin)

    return parse_resume(dest)


def _load_body(docx_path: Path) -> tuple[zipfile.ZipFile, etree._Element, etree._Element, list[etree._Element]]:
    zin = zipfile.ZipFile(docx_path)
    xml = zin.read("word/document.xml")
    parser = etree.XMLParser(remove_blank_text=False)
    root = etree.fromstring(xml, parser)
    body = root.find("w:body", NSMAP)
    if body is None:
        zin.close()
        raise ValueError("Resume is missing word/document.xml body")
    paragraphs = body.findall("w:p", NSMAP)
    return zin, root, body, paragraphs


def insert_bullet(
    source_docx: Path | str,
    dest_docx: Path | str,
    text: str,
    *,
    after_slot_id: str = "",
) -> ParsedResume:
    src = Path(source_docx)
    dest = Path(dest_docx)
    parsed = parse_resume(src)
    bullets = [slot for slot in parsed.slots if slot.kind == "bullet"]
    if not bullets:
        raise ValueError("Resume has no bullet paragraph to copy formatting from")
    template = next((slot for slot in bullets if slot.id == after_slot_id), bullets[-1])
    zin, root, body, paragraphs = _load_body(src)
    try:
        clone = deepcopy(paragraphs[template.para_index])
        _replace_runs_text(clone, text.strip(), prefix_run_count=0)
        paragraphs[template.para_index].addnext(clone)
        new_xml = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        _write_document_xml(src, dest, new_xml, zin)
    finally:
        zin.close()
    return parse_resume(dest)


def replace_paragraph_text(
    source_docx: Path | str,
    dest_docx: Path | str,
    para_index: int,
    new_text: str,
) -> ParsedResume:
    src = Path(source_docx)
    dest = Path(dest_docx)
    parsed = parse_resume(src)
    text = str(new_text or "").strip()
    if not text:
        raise ValueError("Each resume line needs text before it can be saved.")
    line = next((item for item in parsed.paragraphs if item["index"] == para_index), None)
    if line is None:
        raise ValueError(f"Unknown resume line {para_index}")
    if line.get("kind") == "heading":
        raise ValueError("Section headings stay as they are.")
    slot_id = line.get("slot_id")
    if slot_id:
        return apply_slot_replacements(src, dest, {slot_id: text})
    current = str(line.get("text") or "").strip()
    if text == current:
        if src.resolve() != dest.resolve():
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(src.read_bytes())
        return parse_resume(dest)
    zin, root, body, paragraphs = _load_body(src)
    try:
        if para_index < 0 or para_index >= len(paragraphs):
            raise ValueError(f"Unknown resume line {para_index}")
        _replace_runs_text(paragraphs[para_index], text, prefix_run_count=0)
        new_xml = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        _write_document_xml(src, dest, new_xml, zin)
    finally:
        zin.close()
    return parse_resume(dest)


def remove_bullet(
    source_docx: Path | str,
    dest_docx: Path | str,
    slot_id: str,
) -> ParsedResume:
    src = Path(source_docx)
    dest = Path(dest_docx)
    parsed = parse_resume(src)
    slot = parsed.slot_map().get(slot_id)
    if slot is None or slot.kind != "bullet":
        raise ValueError(f"Unknown resume bullet {slot_id}")
    zin, root, body, paragraphs = _load_body(src)
    try:
        body.remove(paragraphs[slot.para_index])
        new_xml = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        _write_document_xml(src, dest, new_xml, zin)
    finally:
        zin.close()
    return parse_resume(dest)


def _strip_text_nodes(root: etree._Element) -> etree._Element:
    clone = deepcopy(root)
    for node in clone.xpath(".//w:t", namespaces=NSMAP):
        node.text = ""
        if node.tail:
            node.tail = ""
    return clone


def style_fingerprint(docx_path: Path | str) -> dict[str, Any]:
    path = Path(docx_path)
    hashes: dict[str, str] = {}
    with zipfile.ZipFile(path) as zf:
        for name in sorted(zf.namelist()):
            data = zf.read(name)
            if name == "word/document.xml":
                root = etree.fromstring(data)
                stripped = _strip_text_nodes(root)
                for node in stripped.xpath(".//w:t", namespaces=NSMAP):
                    node.attrib.pop(f"{{{XML_NS}}}space", None)
                data = etree.tostring(stripped)
            hashes[name] = hashlib.sha256(data).hexdigest()

        document = etree.fromstring(zf.read("word/document.xml"))
        run_props = []
        para_props = []
        for i, para in enumerate(document.findall(".//w:p", NSMAP)):
            ppr = para.find("w:pPr", NSMAP)
            para_props.append(etree.tostring(ppr) if ppr is not None else b"")
            for j, run in enumerate(para.findall(".//w:r", NSMAP)):
                rpr = run.find("w:rPr", NSMAP)
                run_props.append(
                    {
                        "p": i,
                        "r": j,
                        "rPr": etree.tostring(rpr).decode("utf-8") if rpr is not None else "",
                    }
                )
        sect = document.find(".//w:sectPr", NSMAP)
        sect_xml = etree.tostring(sect).decode("utf-8") if sect is not None else ""

    return {
        "part_hashes": hashes,
        "run_properties": run_props,
        "paragraph_properties": [
            hashlib.sha256(p).hexdigest() for p in para_props
        ],
        "sectPr": sect_xml,
        "run_count": len(run_props),
        "paragraph_count": len(para_props),
    }


def compare_formatting(before: Path | str, after: Path | str) -> dict[str, Any]:
    a = style_fingerprint(before)
    b = style_fingerprint(after)
    mismatches: list[str] = []
    if a["run_count"] != b["run_count"]:
        mismatches.append(f"run_count {a['run_count']} != {b['run_count']}")
    if a["paragraph_count"] != b["paragraph_count"]:
        mismatches.append(
            f"paragraph_count {a['paragraph_count']} != {b['paragraph_count']}"
        )
    if a["sectPr"] != b["sectPr"]:
        mismatches.append("section properties (margins/page size) changed")
    if a["paragraph_properties"] != b["paragraph_properties"]:
        mismatches.append("paragraph properties changed")
    if a["run_properties"] != b["run_properties"]:
        mismatches.append("run properties (fonts/sizes/bold/color) changed")
    for part, digest in a["part_hashes"].items():
        if part == "word/document.xml":
            if b["part_hashes"].get(part) != digest:
                mismatches.append("document.xml structure/styles changed beyond text nodes")
            continue
        if b["part_hashes"].get(part) != digest:
            mismatches.append(f"package part changed: {part}")
    # xml:space on text nodes is not a font/size/margin/style property; ignore it
    # when hashing document structure after run-level text replacement.
    return {
        "identical_formatting": not mismatches,
        "mismatches": mismatches,
        "before_runs": a["run_count"],
        "after_runs": b["run_count"],
    }


def replacements_from_model(parsed: ParsedResume, model_json: dict[str, Any]) -> dict[str, str]:
    """Accept structured JSON that only names existing slots."""
    out: dict[str, str] = {}
    slot_map = parsed.slot_map()
    summary = model_json.get("summary")
    if isinstance(summary, str) and summary.strip() and "summary" in slot_map:
        out["summary"] = summary.strip()
    for item in model_json.get("bullets") or []:
        if not isinstance(item, dict):
            continue
        slot_id = str(item.get("id") or "")
        text = item.get("text")
        if slot_id in slot_map and isinstance(text, str) and text.strip():
            out[slot_id] = text.strip()
    for item in model_json.get("skills") or []:
        if not isinstance(item, dict):
            continue
        slot_id = str(item.get("id") or "")
        text = item.get("text")
        if slot_id in slot_map and isinstance(text, str) and text.strip():
            out[slot_id] = text.strip()
    return out


def current_replacements(parsed: ParsedResume) -> dict[str, str]:
    result: dict[str, str] = {}
    for slot in parsed.slots:
        result[slot.id] = slot.text
    return result


def word_diff(before: str, after: str) -> list[dict[str, str]]:
    a = before.split()
    b = after.split()
    # Classic LCS diff for short resume bullets.
    n, m = len(a), len(b)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            if a[i] == b[j]:
                dp[i][j] = 1 + dp[i + 1][j + 1]
            else:
                dp[i][j] = max(dp[i + 1][j], dp[i][j + 1])
    i = j = 0
    chunks: list[dict[str, str]] = []

    def push(op: str, token: str) -> None:
        if chunks and chunks[-1]["op"] == op:
            chunks[-1]["text"] += " " + token
        else:
            chunks.append({"op": op, "text": token})

    while i < n and j < m:
        if a[i] == b[j]:
            push("equal", a[i])
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            push("delete", a[i])
            i += 1
        else:
            push("insert", b[j])
            j += 1
    while i < n:
        push("delete", a[i])
        i += 1
    while j < m:
        push("insert", b[j])
        j += 1
    return chunks


def build_diff(base: ParsedResume, tailored: ParsedResume) -> dict[str, Any]:
    base_map = {s.id: s for s in base.slots}
    changes = []
    for slot in tailored.slots:
        original = base_map.get(slot.id)
        before = original.text if original else ""
        after = slot.text
        if before != after:
            changes.append(
                {
                    "id": slot.id,
                    "kind": slot.kind,
                    "label": slot.label,
                    "before": before,
                    "after": after,
                    "tokens": word_diff(before, after),
                }
            )
    return {"changed": len(changes), "slots": changes}


# silence unused import warning if escape is unused
_ = escape
_ = io
