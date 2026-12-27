#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote, urljoin, urlparse

import fitz
import requests

SOURCE_ROOT = "https://class.appedtech.com/school/"
SOURCE_ROOT_HOST = "class.appedtech.com"
RELEASE_TAG = "school-source-2014-2017"
EXCLUDED_SOURCE_FILES = {
    "YemenBooks2023/book_1/science_part1_1th-old.rar": "نسخة قديمة مستبدلة من الجزء الأول؛ احتُفظ بالنسخة الأحدث المعتمدة.",
    "YemenBooks2023/book_1/science_1st.rar": "ملف مطابق تماماً للجزء الأول المعتمد من العلوم للصف الأول؛ مصدر مكرر للملف نفسه.",
    "YemenBooks2023/book_9/arabic_part1_8th.rar": "ملف الصف الثامن مرفوع بالخطأ داخل مجلد الصف التاسع؛ النسخة الصحيحة محفوظة ضمن الصف الثامن.",
    "YemenBooks2023/book_12/f11.rar": "محتوى الملف صفحة برنامج انطلق بصيغة HTML وليس كتاباً مدرسياً؛ أُخرج من فهرس الكتب.",
}
SOURCE_ANOMALIES = [
    {
        "source_path": "YemenBooks2023/book_7/science_7th.rar",
        "grade": 7,
        "subject": "science",
        "treatment": "inferred_part_1",
        "reason": "يوجد science_part2_7th.rar ولا يوجد ملف part1 مسمى صراحة؛ اعتمد هذا الملف كجزء أول مع إبقاء اسم المصدر الأصلي.",
    },
    {
        "source_path": "YemenBooks2023/book_3/science_3rd.rar",
        "grade": 3,
        "subject": "science",
        "treatment": "combined_full_copy",
        "reason": "النسخة ذات 308 صفحات تقابل مجموع الجزأين المنفصلين 162 + 146 صفحة؛ تعرض كنسخة مجمعة كاملة، وليست جزءاً ثالثاً.",
    },
    {
        "source_path": "YemenBooks2023/book_2/science_2nd.rar",
        "grade": 2,
        "subject": "science",
        "treatment": "unsegmented_complete_with_part_1_only",
        "reason": "المصدر يحتوي ملفاً كاملاً غير مرقم وملف part1، ولا يظهر ملف part2؛ لم يُفترض وجود جزء ثانٍ غير موجود.",
    },
]
USER_AGENT = "TanweerBooksImporter/1.0 (+https://github.com/majd7772233-a11y/tanweer-books)"
MAX_ARCHIVE_BYTES = 1024 * 1024 * 1024
MAX_EXPANDED_BYTES = 2 * 1024 * 1024 * 1024
MAX_ARCHIVE_FILES = 5000
REQUEST_TIMEOUT = (20, 180)
RETRY_COUNT = 4

SUBJECTS = [
    ("english_work", "اللغة الإنجليزية (كتاب التدريبات)", "🇬🇧", "englishwork"),
    ("english_handwriting", "الخط الإنجليزي", "✍️", "englishhandwriting"),
    ("english_handwriting_work", "تدريبات الخط الإنجليزي", "✍️", "englishhandwritingwork"),
    ("biology_act", "أنشطة وتجارب الأحياء", "🧪", "biologyactivities"),
    ("chemistry_act", "أنشطة وتجارب الكيمياء", "🧪", "chemistryactivities"),
    ("physics_act", "أنشطة وتجارب الفيزياء", "🧪", "physicsactivities"),
    ("math_exercises", "تمارين الرياضيات", "📝", "mathexercises"),
    ("biology", "الأحياء", "🧬", "biology"),
    ("chemistry", "الكيمياء", "⚗️", "chemistry"),
    ("physics", "الفيزياء", "⚡", "physics"),
    ("english", "اللغة الإنجليزية", "🇬🇧", "englishpupils"),
    ("arabic", "اللغة العربية", "📖", "arabic"),
    ("math", "الرياضيات", "📐", "math"),
    ("quran", "القرآن الكريم", "✨", "quran"),
    ("islamic", "التربية الإسلامية", "🕌", "islamic"),
    ("history", "التاريخ", "🏛️", "history"),
    ("geography", "الجغرافيا", "🧭", "geography"),
    ("civics", "التربية الوطنية", "🇾🇪", "nationaleducation"),
    ("science", "العلوم", "🔬", "science"),
    ("computer", "الحاسوب وتقنية المعلومات", "💻", "computer"),
    ("reading", "القراءة والمطالعة", "📖", "reading"),
    ("syntax", "النحو والصرف", "📚", "syntax"),
    ("literature", "الأدب والنصوص", "📚", "literature"),
    ("sirah", "السيرة النبوية", "🕌", "sirprophet"),
    ("hadith", "الحديث والفقه", "🕌", "hadith"),
    ("eman", "التربية الإيمانية", "✨", "eman"),
    ("yemen_society", "المجتمع اليمني", "🇾🇪", "ymenisociety"),
    ("economics", "الاقتصاد", "📊", "economics"),
    ("sociology", "علم الاجتماع", "👥", "sociology"),
    ("philosophy", "الفلسفة", "📚", "philosophy"),
    ("logic", "المنطق", "🧠", "logic"),
    ("cartography", "مبادئ علم الخرائط", "🗺️", "cartography"),
    ("psychology", "علم النفس", "🧠", "psychology"),
    ("social_studies", "الدراسات الاجتماعية", "🌍", "socialstudies"),
    ("kindergarten", "رياض الأطفال", "🧸", "kindergarten"),
]
def log(message: str) -> None:
    print(message, flush=True)

def request(url: str, method: str = "GET", stream: bool = False):
    if urlparse(url).hostname != SOURCE_ROOT_HOST:
        raise RuntimeError("Refusing to access a URL outside the approved book source host: " + url)
    last_error = None
    for attempt in range(RETRY_COUNT):
        try:
            response = requests.request(
                method, url, headers={"User-Agent": USER_AGENT},
                timeout=REQUEST_TIMEOUT, allow_redirects=True, stream=stream
            )
            if urlparse(response.url).hostname != SOURCE_ROOT_HOST:
                response.close()
                raise RuntimeError("Source redirected outside the approved host: " + url)
            if response.status_code in (429, 500, 502, 503, 504):
                wait = min(30, 2 ** attempt)
                log(f"Transient HTTP {response.status_code}; retrying in {wait}s: {url}")
                response.close()
                time.sleep(wait)
                continue
            response.raise_for_status()
            return response
        except Exception as exc:
            last_error = exc
            if attempt + 1 < RETRY_COUNT:
                time.sleep(min(20, 2 ** attempt))
    raise RuntimeError(f"Request failed after retries: {url}: {last_error}")

class LinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs = []
    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            href = dict(attrs).get("href")
            if href:
                self.hrefs.append(html.unescape(href.strip()))

def in_allowed_tree(url: str) -> bool:
    p = urlparse(url)
    if p.hostname != SOURCE_ROOT_HOST:
        return False
    path = p.path
    return (
        path.startswith("/school/Student/Basic/")
        or path.startswith("/school/Student/Secondary/")
        or path.startswith("/school/YemenBooks2023/")
    )

def crawl_source() -> tuple[list[str], set[str]]:
    roots = [
        urljoin(SOURCE_ROOT, "Student/Basic/"),
        urljoin(SOURCE_ROOT, "Student/Secondary/"),
        urljoin(SOURCE_ROOT, "YemenBooks2023/"),
    ]
    queue = list(roots)
    visited: set[str] = set()
    files: set[str] = set()
    while queue:
        directory = queue.pop(0)
        if directory in visited:
            continue
        visited.add(directory)
        response = request(directory)
        try:
            parser = LinkParser()
            parser.feed(response.text)
        finally:
            response.close()
        found = 0
        for href in parser.hrefs:
            if not href or href.startswith(("#", "?")):
                continue
            candidate = urljoin(directory, href)
            parsed = urlparse(candidate)
            if parsed.query or parsed.fragment or not in_allowed_tree(candidate):
                continue
            if candidate.rstrip("/") == directory.rstrip("/"):
                continue
            name = PurePosixPath(parsed.path).name
            if not name or name in (".", "..") or name.lower().startswith(("index.", "parent")):
                continue
            if parsed.path.endswith("/"):
                queue.append(candidate)
            elif parsed.path.lower().endswith((".rar", ".pdf")):
                files.add(candidate)
                found += 1
        log(f"Indexed {directory} — {found} archive/PDF files; directories visited: {len(visited)}")
        if len(visited) > 1000:
            raise RuntimeError("Source tree exceeded 1000 directories; refusing an unexpectedly broad crawl.")
    expected = []
    for grade in range(2, 10):
        expected.append(f"/school/Student/Basic/{grade}/")
    for grade in (10, 11, 12):
        expected.append(f"/school/Student/Secondary/{grade}/")
    for grade in range(1, 13):
        expected.append(f"/school/YemenBooks2023/book_{grade}/")
    expected.append("/school/YemenBooks2023/book_kg/")
    missing = [p for p in expected if not any(urlparse(v).path == p for v in visited)]
    if missing:
        raise RuntimeError("Source inventory is incomplete; required directories missing: " + ", ".join(missing))
    if not files:
        raise RuntimeError("No .rar or .pdf files were discovered from the approved source roots.")
    return sorted(files), visited

def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def slug(value: str, limit: int = 48) -> str:
    value = value.lower().strip()
    value = re.sub(r"[^a-z0-9\u0600-\u06ff]+", "-", value)
    value = value.strip("-") or "unknown"
    return value[:limit].strip("-") or "unknown"

def source_context(source_url: str) -> dict:
    path = unquote(urlparse(source_url).path)
    rel = path.split("/school/", 1)[-1]
    parts = [p for p in rel.split("/") if p]
    if parts and parts[0] == "YemenBooks2023":
        edition_year = 2017
        grade_token = parts[1] if len(parts) > 1 else "unknown"
        m = re.fullmatch(r"book_(\d+)", grade_token, re.I)
        grade_id = int(m.group(1)) if m else (0 if grade_token.lower() == "book_kg" else 0)
        grade_label = "رياض الأطفال" if grade_token.lower() == "book_kg" else str(grade_id)
        track = None
    elif parts and parts[0] == "Student":
        edition_year = 2014
        grade_id = 0
        grade_label = "غير محدد"
        track = None
        for idx, item in enumerate(parts):
            if item.isdigit():
                grade_id = int(item)
                grade_label = str(grade_id)
            if item.lower() in ("scientific", "literary"):
                track = item.lower()
        if grade_id == 0:
            raise RuntimeError("Could not determine grade from old edition path: " + source_url)
    else:
        raise RuntimeError("Unrecognized book source path: " + source_url)
    return {
        "edition_year": edition_year,
        "edition_id": f"yemen-curriculum-{edition_year}",
        "grade_id": grade_id,
        "grade_label": grade_label,
        "track": track,
        "source_path": rel,
    }

def source_relative_path(source_url: str) -> str:
    path = unquote(urlparse(source_url).path)
    return path.split("/school/", 1)[-1] if "/school/" in path else path.lstrip("/")


def detect_subject(source_url: str, member_path: str) -> tuple[str, str, str, str]:
    context = source_context(source_url)
    stem = Path(unquote(urlparse(source_url).path)).stem.lower().strip()
    compact = re.sub(r"[^a-z0-9]", "", stem)

    # Match the archive itself before considering its parent directory. Some old
    # Arabic/ folders contain separate Literature, Reading and Syntax books.
    ordered = [
        (r"^englishworkcrescenthandwriting", "english_handwriting_work"),
        (r"^englishcrescenthandwriting", "english_handwriting"),
        (r"^(neighborhoodsactivities|biologyactions|biologyactivities)", "biology_act"),
        (r"^(chemistryactivities|chemistryactions)", "chemistry_act"),
        (r"^(physicsactivities|physicsactions|physicalactions)", "physics_act"),
        (r"^(exercisemathemat(ics|ic)|exercisemathe)", "math_exercises"),
        (r"^principlescartography", "cartography"),
        (r"^(principlesphilosophy|phylasophy|philosophy)", "philosophy"),
        (r"^(principleseconomy|economic|economics)", "economics"),
        (r"^psychology", "psychology"),
        (r"^sociology", "sociology"),
        (r"^logic", "logic"),
        (r"^neighborhoods$", "biology"),
        (r"^physical$", "physics"),
        (r"^physics", "physics"),
        (r"^biology", "biology"),
        (r"^chemistry", "chemistry"),
        (r"^(al_eiman|eman)", "eman"),
        (r"^(al_sira|sirprophet)", "sirah"),
        (r"^(al_hadith_fikh|hadith)", "hadith"),
        (r"^english_work", "english_work"),
        (r"^(english_pubils|english_pupils|english[12])", "english"),
        (r"^arabic", "arabic"),
        (r"^mathematics3$", "math_exercises" if context["grade_id"] >= 10 else "math"),
        (r"^(mathematics|mathematic)", "math"),
        (r"^(holy_quran|quran)", "quran"),
        (r"^reading", "reading"),
        (r"^(nahw|syntax)", "syntax"),
        (r"^(nosos|texts|literature)", "literature"),
        (r"^(social_studies|socialstudies|social_edu)", "social_studies"),
        (r"^(geographic|geography)", "geography"),
        (r"^history", "history"),
        (r"^national_education", "civics"),
        (r"^computer", "computer"),
        (r"^islamic", "islamic"),
        (r"^science", "science"),
        (r"^(yemeni_society|ymenisociety)", "yemen_society"),
    ]
    subject_id = None
    for pattern, candidate in ordered:
        if re.match(pattern, stem, re.IGNORECASE) or re.match(pattern, compact, re.IGNORECASE):
            subject_id = candidate
            break

    if context["grade_id"] == 0 and context["edition_year"] == 2017:
        subject_id = "kindergarten"

    if not subject_id:
        # Parent-folder fallback is intentionally last: it must never override
        # a more precise subject named by the archive itself.
        parents = [re.sub(r"[^a-z0-9]", "", part.lower())
                   for part in PurePosixPath(urlparse(source_url).path).parts[:-1]]
        parent_map = {
            "biology": "biology", "chemistry": "chemistry", "physics": "physics",
            "computer": "computer", "english": "english", "islamic": "islamic",
            "quran": "quran", "mathematics": "math", "arabic": "arabic",
            "history": "history", "geographic": "geography",
        }
        for parent in reversed(parents):
            if parent in parent_map:
                subject_id = parent_map[parent]
                break

    definitions = {item[0]: item[1:] for item in SUBJECTS}
    if subject_id in definitions:
        subject_name, icon, token = definitions[subject_id]
        return subject_id, subject_name, icon, token

    fallback = Path(urlparse(source_url).path).stem
    if fallback.lower().startswith("book_"):
        fallback = Path(member_path).stem
    return slug(fallback), f"كتاب {fallback.replace('_', ' ').replace('-', ' ')}", "📕", slug(fallback, 24)


def detect_part(source_url: str, member_path: str, grade_id: int, subject_id: str | None = None) -> int | None:
    stem = Path(urlparse(source_url).path).stem.lower().strip()
    compact = re.sub(r"[^a-z0-9]", "", stem)
    rel = source_relative_path(source_url).lower()
    if rel == "yemenbooks2023/book_7/science_7th.rar":
        return 1

    # These are independent companion books, not numbered volumes.
    if subject_id in {"math_exercises", "english_handwriting", "english_handwriting_work"}:
        return None
    # EnglishPubils1/2/3 and EnglishWork1/2/3 denote the grade-level series,
    # not Part 1/2/3 of the same grade's book.
    if re.match(r"^english(pubils|pupils|work)[123]$", compact):
        return None

    explicit = re.search(r"(?:^|[_\-\s])part[_\-\s]?([1-9])(?:\D|$)", stem)
    if explicit:
        return int(explicit.group(1))

    # Older directories used Mathematics1, Quran2, Reading1, etc.
    # Preserve only actual numeric suffixes; Mathematics3 at secondary level
    # was classified as the separate exercise book above.
    if urlparse(source_url).path.startswith("/school/Student/"):
        match = re.search(r"([1-9])$", compact)
        if match:
            return int(match.group(1))
    return None


def detect_track(source_url: str, source_meta: dict, subject_id: str) -> str | None:
    track = source_meta.get("track")
    if source_meta.get("edition_year") != 2017 or int(source_meta.get("grade_id", 0)) < 11:
        return track

    filename = Path(unquote(urlparse(source_url).path)).stem.lower()
    if subject_id in {"geography", "history", "economics", "sociology", "psychology",
                      "philosophy", "logic", "cartography"}:
        return "literary"
    if subject_id == "math" and "lit" in filename:
        return "literary"
    if subject_id == "math_exercises" and "lit" in filename:
        return "literary"
    if subject_id in {"biology", "biology_act", "chemistry", "chemistry_act", "physics",
                      "physics_act", "computer", "math", "math_exercises"}:
        return "scientific"
    return track

def validate_pdf(path: Path) -> tuple[int, str | None, str]:
    if not path.is_file() or path.stat().st_size < 100:
        raise RuntimeError("Empty or invalid PDF: " + str(path))
    with path.open("rb") as stream:
        if stream.read(5) != b"%PDF-":
            raise RuntimeError("File does not start with a PDF header: " + str(path))
    try:
        document = fitz.open(path)
        if document.page_count < 1:
            raise RuntimeError("PDF contains zero pages: " + str(path))
        metadata_title = (document.metadata or {}).get("title") or None
        first_text = document[0].get_text()[:1200] if document.page_count else ""
        pages = document.page_count
        document.close()
        return pages, metadata_title, first_text
    except Exception as exc:
        raise RuntimeError(f"PDF validation failed for {path}: {exc}") from exc

def inspect_archive(archive: Path, seven_zip: str) -> list[dict]:
    result = subprocess.run([seven_zip, "l", "-slt", str(archive)], text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
    if result.returncode != 0:
        raise RuntimeError("7-Zip could not list archive: " + archive.name + "\n" + result.stdout[-3000:])
    records = []
    current = {}
    for line in result.stdout.splitlines():
        if not line.strip():
            if current.get("Path"):
                records.append(current)
            current = {}
            continue
        if " = " in line:
            key, value = line.split(" = ", 1)
            current[key.strip()] = value.strip()
    if current.get("Path"):
        records.append(current)
    safe_records = []
    total = 0
    for record in records:
        name = record.get("Path", "")
        # 7-Zip emits the archive itself as the first -slt record using its
        # absolute extraction-runner path. It is not an archive member.
        if not name or name == archive.name or Path(name).name == archive.name:
            continue
        normalized = name.replace("\\", "/")
        pure = PurePosixPath(normalized)
        if pure.is_absolute() or any(part in ("..", "") for part in pure.parts) or ":" in pure.parts[0]:
            raise RuntimeError("Unsafe archive member path rejected: " + name)
        if record.get("Symbolic Link") or record.get("Hard Link"):
            raise RuntimeError("Link entry rejected in archive: " + name)
        size = int(record.get("Size", "0") or 0)
        total += size
        if total > MAX_EXPANDED_BYTES:
            raise RuntimeError("Archive expands beyond the configured safety limit: " + archive.name)
        if record.get("Folder", "-") != "+":
            safe_records.append({"path": normalized, "size": size})
    if len(safe_records) > MAX_ARCHIVE_FILES:
        raise RuntimeError("Archive contains too many files: " + archive.name)
    return safe_records

def extract_archive(archive: Path, destination: Path, seven_zip: str) -> list[Path]:
    members = inspect_archive(archive, seven_zip)
    if not members:
        raise RuntimeError("Archive contains no files: " + archive.name)
    destination.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [seven_zip, "x", "-y", "-aoa", "-o" + str(destination), str(archive)],
        text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=3600
    )
    if result.returncode != 0:
        raise RuntimeError("7-Zip extraction failed: " + archive.name + "\n" + result.stdout[-5000:])
    root = destination.resolve()
    extracted = []
    for path in destination.rglob("*"):
        if path.is_symlink():
            raise RuntimeError("Symlink detected after extraction: " + str(path))
        resolved = path.resolve()
        if root not in resolved.parents and resolved != root:
            raise RuntimeError("Archive escaped the extraction directory: " + str(path))
        if path.is_file() and path.suffix.lower() == ".pdf":
            extracted.append(path)
    return sorted(extracted)

def make_book(source_url: str, source_meta: dict, member: Path, archive_name: str,
              temp_root: Path) -> dict:
    pages, metadata_title, cover_text = validate_pdf(member)
    digest = sha256_file(member)
    subject_id, subject_name, subject_icon, asset_subject = detect_subject(source_url, member.name)
    grade_id = source_meta["grade_id"]
    part_number = detect_part(source_url, member.name, grade_id, subject_id)
    track = detect_track(source_url, source_meta, subject_id)
    grade_key = "kg" if grade_id == 0 else str(grade_id)
    source_filename = Path(unquote(urlparse(source_url).path)).name
    age_range = None
    if grade_id == 0:
        match = re.search(r"kg([0-9])-([0-9])", source_filename.lower())
        if match:
            age_range = f"{match.group(1)}-{match.group(2)}"

    family_track = track or "general"
    family_suffix = f"-age-{age_range}" if age_range else ""
    family_id = f"family-{grade_key}-{family_track}-{subject_id}-p{part_number or 0}{family_suffix}"
    member_rel = member.relative_to(temp_root).as_posix() if temp_root in member.parents else member.name
    book_seed = "|".join([source_meta["edition_id"], family_id, source_url, member_rel])
    book_id = "book-" + hashlib.sha256(book_seed.encode("utf-8")).hexdigest()[:20]

    source_rel = source_relative_path(source_url)
    volume_kind = "part" if part_number else "single_file"
    source_note = None
    contains_parts = None
    if source_rel == "YemenBooks2023/book_3/science_3rd.rar":
        volume_kind = "combined_full_copy"
        contains_parts = [1, 2]
        source_note = "النسخة ذات 308 صفحات تقابل مجموع science_part1_3th (162) وscience_part2_3th (146)؛ هذه نسخة مجمعة لا جزء ثالث."
    elif source_rel == "YemenBooks2023/book_2/science_2nd.rar":
        volume_kind = "unsegmented_complete"
        source_note = "المصدر يحتوي هذا الملف الكامل وscience_part1_2th فقط، ولا يسرد science_part2_2th."
    elif source_rel == "YemenBooks2023/book_7/science_7th.rar":
        volume_kind = "part"
        source_note = "اعتمد كجزء أول لأن فهرس الصف يسرد science_part2_7th ولا يسرد part1 آخر."

    if subject_id == "kindergarten":
        title = f"رياض الأطفال — الفئة العمرية {age_range} سنوات" if age_range else "رياض الأطفال"
    elif subject_id == "math_exercises":
        title = "تمارين الرياضيات"
    elif subject_id in {"biology_act", "chemistry_act", "physics_act"}:
        title = subject_name
    elif source_rel == "YemenBooks2023/book_3/science_3rd.rar":
        title = "كتاب العلوم — نسخة مجمّعة (الجزءان 1 و2)"
    elif source_rel == "YemenBooks2023/book_2/science_2nd.rar":
        title = "كتاب العلوم — ملف كامل غير مقسّم"
    elif part_number:
        title = f"كتاب {subject_name} — الجزء {part_number}"
    else:
        title = f"كتاب {subject_name}"

    return {
        "id": book_id,
        "book_family_id": family_id,
        "edition_id": source_meta["edition_id"],
        "edition_year": source_meta["edition_year"],
        "edition": f"نسخة الغلاف {source_meta['edition_year']}",
        "grade_id": grade_id,
        "grade_key": grade_key,
        "grade_label": "رياض الأطفال" if grade_id == 0 else source_meta["grade_label"],
        "track": track,
        "subject_id": subject_id,
        "subject_name": subject_name,
        "subject_icon": subject_icon,
        "asset_subject_token": asset_subject,
        "title": title,
        "part_number": part_number,
        "source_url": source_url,
        "source_path": source_meta["source_path"],
        "source_directory": "/".join(source_meta["source_path"].split("/")[:-1]),
        "source_filename": source_filename,
        "source_archive": archive_name,
        "volume_kind": volume_kind,
        **({"contains_parts": contains_parts} if contains_parts else {}),
        **({"source_note": source_note} if source_note else {}),
        **({"part_detection_note": source_note} if source_rel == "YemenBooks2023/book_7/science_7th.rar" else {}),
        "archive_member": member_rel,
        "sha256": digest,
        "size_bytes": member.stat().st_size,
        "size_mb": round(member.stat().st_size / (1024 * 1024), 2),
        "page_count": pages,
        "pdf_metadata_title": metadata_title,
        "cover_text_preview": cover_text[:500],
        "needs_review": subject_id not in {item[0] for item in SUBJECTS},
        "curriculum_id": "yemen-national-curriculum",
        "curriculum_name": "المنهج اليمني",
        "print_year": source_meta["edition_year"],
        **({"age_range_years": age_range} if age_range else {}),
        "asset_name": None,
        "download_url": "",
    }

def get_remote_meta(url: str) -> dict:
    response = request(url, "HEAD")
    try:
        return {
            "size_bytes": int(response.headers.get("Content-Length", "0") or 0),
            "etag": response.headers.get("ETag"),
            "last_modified": response.headers.get("Last-Modified"),
            "content_type": response.headers.get("Content-Type"),
        }
    finally:
        response.close()

def download_source(url: str, destination: Path) -> dict:
    response = request(url, "GET", stream=True)
    try:
        content_type = (response.headers.get("Content-Type") or "").lower()
        if "text/html" in content_type:
            raise RuntimeError("Archive download returned HTML instead of a file: " + url)
        expected = int(response.headers.get("Content-Length", "0") or 0)
        if expected > MAX_ARCHIVE_BYTES:
            raise RuntimeError("Source archive exceeds the size limit: " + url)
        digest = hashlib.sha256()
        total = 0
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("wb") as output:
            for chunk in response.iter_content(1024 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_ARCHIVE_BYTES:
                    raise RuntimeError("Downloaded source file exceeded the size limit: " + url)
                digest.update(chunk)
                output.write(chunk)
        if total == 0:
            raise RuntimeError("Downloaded empty source file: " + url)
        if expected and total != expected:
            raise RuntimeError(f"Downloaded size mismatch for {url}: expected {expected}, got {total}")
        return {
            "size_bytes": total,
            "etag": response.headers.get("ETag"),
            "last_modified": response.headers.get("Last-Modified"),
            "sha256": digest.hexdigest(),
        }
    finally:
        response.close()

def gh_json(args: list[str]) -> dict:
    result = subprocess.run(["gh"] + args, text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=120)
    if result.returncode != 0:
        raise RuntimeError("GitHub CLI failed: gh " + " ".join(args) + "\n" + result.stderr[-3000:])
    try:
        return json.loads(result.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise RuntimeError("GitHub CLI returned invalid JSON for: " + " ".join(args)) from exc

def ensure_release(owner: str, repo: str) -> dict:
    result = subprocess.run(
        ["gh", "release", "view", RELEASE_TAG, "--json", "id,isDraft,url,assets"],
        text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120
    )
    if result.returncode == 0:
        return json.loads(result.stdout)
    create = subprocess.run([
        "gh", "release", "create", RELEASE_TAG,
        "--title", "Yemen School Books — Source Editions 2014 + 2017",
        "--notes", "Imported and verified textbook PDFs from class.appedtech.com/school/. Immutable SHA-256 named assets; catalogue is generated by the Import School Books workflow.",
        "--draft", "--target", "main"
    ], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    if create.returncode != 0:
        raise RuntimeError("Could not create the textbook source release:\n" + create.stderr)
    return gh_json(["release", "view", RELEASE_TAG, "--json", "id,isDraft,url,assets"])

def upload_missing_assets(owner: str, repo: str, books: list[dict], pdf_store: Path) -> dict:
    unique_by_hash = {}
    for book in books:
        unique_by_hash.setdefault(book["sha256"], book)
    if len(unique_by_hash) > 950:
        raise RuntimeError(f"{len(unique_by_hash)} unique PDFs exceed the single-release safety ceiling (950); no catalogue was published.")
    release = ensure_release(owner, repo)
    existing = {asset.get("name") for asset in release.get("assets", [])}
    hash_to_asset = {}
    for digest, book in unique_by_hash.items():
        token = digest[:16]
        # Filename remains compatible with Tanweer's legacy release parser:
        # subject-grade-part-hash.pdf
        subject_token = book.get("asset_subject_token") or book["subject_id"]
        asset_name = book.get("asset_name") or f"{subject_token}-{book['grade_id']}-{book['part_number'] or 0}-{token}.pdf"
        book["asset_name"] = asset_name
        hash_to_asset[digest] = asset_name
        if asset_name in existing:
            continue
        local_pdf = pdf_store / (digest + ".pdf")
        if not local_pdf.is_file():
            # The source archive is unchanged but its asset is absent in the release.
            raise RuntimeError("A required PDF is not in the local processing cache and missing from the release: " + asset_name)
        renamed = pdf_store / asset_name
        if local_pdf.name != asset_name:
            shutil.copy2(local_pdf, renamed)
        else:
            renamed = local_pdf
        result = subprocess.run(
            ["gh", "release", "upload", RELEASE_TAG, str(renamed)],
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600
        )
        if result.returncode != 0:
            raise RuntimeError("Asset upload failed for " + asset_name + ":\n" + result.stderr[-3000:])
        existing.add(asset_name)
        log("Uploaded " + asset_name)
    release = gh_json(["release", "view", RELEASE_TAG, "--json", "id,isDraft,url,assets"])
    existing = {asset.get("name"): asset for asset in release.get("assets", [])}
    missing = sorted(set(hash_to_asset.values()) - set(existing))
    if missing:
        raise RuntimeError("Release verification failed; missing assets: " + ", ".join(missing[:20]))
    # Publish only after every PDF asset has been uploaded and verified.
    if release.get("isDraft"):
        # Use the supported gh release edit command. The previous raw REST call
        # returned 404 in Actions even though the draft release and all assets
        # existed. This command resolves the release by its tag and publishes it.
        publish = subprocess.run([
            "gh", "release", "edit", RELEASE_TAG, "--draft=false",
            "--repo", f"{owner}/{repo}"
        ], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
        if publish.returncode != 0:
            raise RuntimeError("All assets uploaded but release could not be published:\\n" + publish.stderr)
        release = gh_json(["release", "view", RELEASE_TAG, "--json", "id,isDraft,url,assets"])
        if release.get("isDraft"):
            raise RuntimeError("Release still reports draft after publish operation.")
    for book in books:
        book["asset_name"] = hash_to_asset[book["sha256"]]
        book["download_url"] = (
            f"https://github.com/{owner}/{repo}/releases/download/{quote(RELEASE_TAG)}/{quote(book['asset_name'])}"
        )
    return release

def legacy_catalog(books: list[dict]) -> list[dict]:
    # Existing Android code derives the Room primary key from grade + subject + part,
    # ignoring the catalogue item's own id and edition. Keep this file compatible:
    # one newest/default edition per current legacy key. catalog.v2.json retains every
    # grade, KG, edition, stream and PDF independently for the edition-aware app update.
    grouped = defaultdict(list)
    for book in books:
        key = (book["grade_id"], book["subject_id"], book["part_number"] or 0)
        grouped[key].append(book)
    selected = []
    for key, candidates in grouped.items():
        candidates.sort(key=lambda b: (b["edition_year"], b["page_count"], b["size_bytes"]), reverse=True)
        selected.append(candidates[0])
    output = []
    for book in selected:
        output.append({
            "id": f"book_{book['grade_id']}_{book['subject_id']}_{book['part_number'] or 0}",
            "grade_id": book["grade_id"],
            "subject_id": book["subject_id"],
            "subject_name": book["subject_name"],
            "subject_icon": book["subject_icon"],
            "title": book["title"],
            "edition": book["edition"],
            "part_number": book["part_number"],
            "asset_name": book["asset_name"],
            "size_bytes": book["size_bytes"],
            "size_mb": book["size_mb"],
            "download_url": book["download_url"],
            "updated_at": book.get("source_last_modified"),
        })
    output.sort(key=lambda b: (b["grade_id"], b["subject_id"], b["part_number"] or 0))
    return output

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--full-refresh", action="store_true")
    parser.add_argument("--owner", default=os.environ.get("GITHUB_REPOSITORY", "").split("/")[0])
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", "").split("/")[-1])
    args = parser.parse_args()
    if not args.owner or not args.repo or not os.environ.get("GH_TOKEN"):
        raise RuntimeError("GITHUB_REPOSITORY and GH_TOKEN are required.")
    seven_zip = shutil.which("7z") or shutil.which("7zz")
    if not seven_zip:
        raise RuntimeError("7-Zip command not found; install 7zip and 7zip-rar in the workflow.")

    manifest_path = Path("source-manifest.json")
    previous = json.loads(manifest_path.read_text("utf-8")) if manifest_path.exists() else {}
    if int(previous.get("schema_version", 0) or 0) < 3:
        log("Source manifest schema is older than 3; rebuilding normalized per-archive records.")
        previous = {}
    old_archives = previous.get("archives", {})
    old_books_by_url = previous.get("books_by_archive", {})
    pdf_store = Path("build/pdfs")
    pdf_store.mkdir(parents=True, exist_ok=True)

    source_files, visited_dirs = crawl_source()
    log(f"Source crawl complete: {len(visited_dirs)} directories and {len(source_files)} RAR/PDF files.")

    archives = dict(old_archives)
    books_by_archive = dict(old_books_by_url)
    processed = 0
    skipped = 0
    excluded_count = 0
    with tempfile.TemporaryDirectory(prefix="tanweer-books-") as work:
        work_root = Path(work)
        for index, source_url in enumerate(source_files, 1):
            log(f"[{index}/{len(source_files)}] Checking {source_url}")
            try:
                remote = get_remote_meta(source_url)
            except Exception as exc:
                # A source that refuses HEAD is downloaded normally below.
                log("HEAD metadata unavailable; source will be downloaded: " + str(exc))
                remote = {}
            old_meta = old_archives.get(source_url, {})
            old_books = old_books_by_url.get(source_url, [])
            source_path = source_relative_path(source_url)
            if source_path in EXCLUDED_SOURCE_FILES:
                archives[source_url] = {
                    **old_meta, **remote, "source_url": source_url,
                    "excluded": True, "exclusion_reason": EXCLUDED_SOURCE_FILES[source_path],
                }
                books_by_archive[source_url] = []
                excluded_count += 1
                log("Excluded non-catalogue or superseded source: " + source_path)
                continue
            # An unchanged source is skipped only if its normalized catalogue records are cached.
            if old_meta and not args.full_refresh and remote:
                same = (
                    remote.get("size_bytes") == old_meta.get("size_bytes")
                    and remote.get("last_modified") == old_meta.get("last_modified")
                    and remote.get("etag") == old_meta.get("etag")
                )
                if same:
                    archives[source_url] = {**old_meta, **remote}
                    books_by_archive[source_url] = old_books
                    skipped += 1
                    continue

            suffix = ".rar" if source_url.lower().endswith(".rar") else ".pdf"
            local_source = work_root / f"source-{index}{suffix}"
            source_download = download_source(source_url, local_source)
            if old_meta.get("sha256") and source_download["sha256"] == old_meta["sha256"]:
                archives[source_url] = {**old_meta, **source_download}
                books_by_archive[source_url] = old_books
                skipped += 1
                continue
            source_meta = source_context(source_url)
            extracted_root = work_root / f"extract-{index}"
            if suffix == ".rar":
                pdfs = extract_archive(local_source, extracted_root, seven_zip)
            else:
                pdfs = [local_source]
                extracted_root.mkdir(parents=True, exist_ok=True)
            if not pdfs:
                raise RuntimeError("Archive has no PDF files; refusing to silently omit it: " + source_url)
            new_books = []
            old_by_member = {book.get("archive_member"): book for book in old_books}
            for pdf in pdfs:
                record = make_book(source_url, source_meta, pdf, local_source.name, extracted_root)
                record["source_last_modified"] = source_download.get("last_modified")
                previous_book = old_by_member.get(record["archive_member"])
                if previous_book:
                    # Keep the edition-scoped ID and the historical release token.
                    record["id"] = previous_book.get("id", record["id"])
                    record["asset_subject_token"] = previous_book.get("asset_subject_token", record["asset_subject_token"])
                    if (previous_book.get("sha256") == record["sha256"]
                            and previous_book.get("part_number") == record["part_number"]):
                        record["asset_name"] = previous_book.get("asset_name")
                        record["download_url"] = previous_book.get("download_url", "")
                target = pdf_store / (record["sha256"] + ".pdf")
                if not target.exists():
                    shutil.copy2(pdf, target)
                new_books.append(record)
            archives[source_url] = {
                **source_download,
                "source_url": source_url,
                "edition_year": source_meta["edition_year"],
                "grade_id": source_meta["grade_id"],
                "grade_label": source_meta["grade_label"],
                "pdf_count": len(new_books),
            }
            books_by_archive[source_url] = new_books
            processed += 1
            log(f"Extracted {len(new_books)} PDF(s) from {source_url}")

    all_books = []
    for source_url in sorted(books_by_archive):
        all_books.extend(books_by_archive[source_url])
    if not all_books:
        raise RuntimeError("No validated textbook PDFs were collected.")
    # Remove duplicate book records only when the same edition, source, and member repeat.
    unique_books = {}
    for book in all_books:
        unique_books[book["id"]] = book
    all_books = sorted(unique_books.values(), key=lambda b: (
        b["grade_id"], b["subject_name"], b.get("track") or "",
        b["subject_id"], b["part_number"] or 0, -b["edition_year"], b["id"]
    ))
    release = upload_missing_assets(args.owner, args.repo, all_books, pdf_store)
    for book in all_books:
        book["release_tag"] = RELEASE_TAG
        book["source_present"] = book["source_url"] in source_files

    default_books = legacy_catalog(all_books)
    catalog = {
        "version": 1,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "total_books": len(default_books),
        "books": default_books,
        "source": "class.appedtech.com/school/",
        "curriculum_id": "yemen-national-curriculum",
        "default_edition_policy": "latest print/cover file per grade/track/subject/part",
        "full_edition_catalog": "catalog.v2.json",
        "release_tag": RELEASE_TAG,
    }
    catalog_v2 = {
        "version": 2,
        "generated_at": catalog["generated_at"],
        "source": {
            "root": SOURCE_ROOT,
            "old_edition": {"id": "yemen-curriculum-2014", "year": 2014, "path": "Student/"},
            "new_edition": {"id": "yemen-curriculum-2017", "year": 2017, "path": "YemenBooks2023/"},
            "fallback": {"release_tag": "books-v1", "visible_in_library": False},
            "curriculum_relationship": "same_yemeni_curriculum_print_or_cover_variants",
        },
        "curriculum": {
            "id": "yemen-national-curriculum",
            "name": "المنهج اليمني",
            "description_ar": "نسختا 2014 و2017 تتبعان المنهج اليمني نفسه. سنة الملف تميّز نسخة الطباعة/الغلاف ومصدر الملف، ولا تعني منهجاً دراسياً مختلفاً؛ الاختلاف في الغلاف والتنسيق غالباً، وقد يختلف ترقيم الصفحات. اعرض النسختين تحت الكتاب وعائلته نفسها، ولا تصفهما كمنهجين منفصلين.",
            "edition_display_policy": "same_curriculum_cover_or_print_variant",
        },
        "total_books": len(all_books),
        "editions": [
            {"id": "yemen-curriculum-2017", "year": 2017, "label": "نسخة الغلاف 2017", "curriculum_id": "yemen-national-curriculum", "is_default": True},
            {"id": "yemen-curriculum-2014", "year": 2014, "label": "نسخة الغلاف 2014", "curriculum_id": "yemen-national-curriculum", "is_default": False},
        ],
        "excluded_source_records": previous.get("excluded_source_records", [
            {"source_path": path, "reason": reason}
            for path, reason in EXCLUDED_SOURCE_FILES.items()
        ]),
        "source_anomalies": SOURCE_ANOMALIES,
        "catalog_notes": {
            "family_identity": "grade + track + subject + part; same family spans the 2014 and 2017 print files when applicable.",
            "part_policy": "Numbered part 1/2 files are volumes of one subject, not separate subjects or alternate editions. Activity books, exercise books and handwriting workbooks have separate subject identities. Source exceptions are recorded in source_anomalies; a combined PDF is not a third part.",
            "edition_policy": "2014 and 2017 are print/cover variants of the same Yemeni curriculum, not separate curricula.",
            "default_policy": "Prefer the 2017 print file when a matching family and part exist; do not merge different parts.",
        },
        "books": all_books,
    }
    Path("catalog.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", "utf-8")
    Path("catalog.v2.json").write_text(json.dumps(catalog_v2, ensure_ascii=False, indent=2) + "\n", "utf-8")
    new_manifest = {
        "schema_version": 3,
        "source_root": SOURCE_ROOT,
        "curriculum_id": "yemen-national-curriculum",
        "excluded_source_files": EXCLUDED_SOURCE_FILES,
        "release_tag": RELEASE_TAG,
        "updated_at": catalog["generated_at"],
        "directories_visited": sorted(visited_dirs),
        "archives": archives,
        "books_by_archive": books_by_archive,
        "total_book_records": len(all_books),
        "total_unique_pdf_hashes": len({b["sha256"] for b in all_books}),
        "excluded_source_records": previous.get("excluded_source_records", [
            {"source_path": path, "reason": reason}
            for path, reason in EXCLUDED_SOURCE_FILES.items()
        ]),
        "source_anomalies": SOURCE_ANOMALIES,
    }
    manifest_path.write_text(json.dumps(new_manifest, ensure_ascii=False, indent=2) + "\n", "utf-8")
    report = {
        "completed_at": catalog["generated_at"],
        "directories_visited": len(visited_dirs),
        "source_files": len(source_files),
        "processed_archives": processed,
        "unchanged_archives_skipped": skipped,
        "full_books_v2_count": len(all_books),
        "legacy_catalog_count": len(default_books),
        "unique_pdf_assets": len({b["sha256"] for b in all_books}),
        "release_asset_count": len(release.get("assets", [])),
        "release_unlinked_assets": max(0, len(release.get("assets", [])) - len({b["asset_name"] for b in all_books})),
        "release_tag": RELEASE_TAG,
        "release_url": release.get("url"),
        "fallback_release_untouched": "books-v1",
        "excluded_source_count": excluded_count,
        "family_count": len({b["book_family_id"] for b in all_books}),
        "curriculum_model": "2014 and 2017 are print/cover variants of the same Yemeni curriculum, not separate curricula.",
        "excluded_sources": [{"source_path": path, "reason": reason} for path, reason in EXCLUDED_SOURCE_FILES.items()],
        "source_anomaly_count": len(SOURCE_ANOMALIES),
        "source_anomalies": SOURCE_ANOMALIES,
    }
    Path("import-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", "utf-8")
    log(json.dumps(report, ensure_ascii=False, indent=2))
    return 0

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        log("IMPORT FAILED — previous catalog files were not replaced by this script if failure occurred before the final write stage.")
        log(str(exc))
        raise
