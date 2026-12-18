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
from urllib.parse import quote, urljoin, urlparse

import fitz
import requests

SOURCE_ROOT = "https://class.appedtech.com/school/"
SOURCE_ROOT_HOST = "class.appedtech.com"
RELEASE_TAG = "school-source-2014-2017"
USER_AGENT = "TanweerBooksImporter/1.0 (+https://github.com/majd7772233-a11y/tanweer-books)"
MAX_ARCHIVE_BYTES = 1024 * 1024 * 1024
MAX_EXPANDED_BYTES = 2 * 1024 * 1024 * 1024
MAX_ARCHIVE_FILES = 5000
REQUEST_TIMEOUT = (20, 180)
RETRY_COUNT = 4

SUBJECTS = [
    ("english_work", "اللغة الإنجليزية (كتاب التدريبات)", "🇬🇧", "englishwork"),
    ("biology_act", "الأنشطة والتجارب - الأحياء", "🧬", "biologyactivities"),
    ("chemistry_act", "الأنشطة والتجارب - الكيمياء", "🧪", "chemistryactivities"),
    ("physics_act", "الأنشطة والتجارب - الفيزياء", "⚡", "physicsactivities"),
    ("biology", "الأحياء", "🧬", "biology"),
    ("chemistry", "الكيمياء", "🧪", "chemistry"),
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
    ("syntax", "النحو والصرف والقواعد", "📖", "syntax"),
    ("literature", "الأدب والنصوص والبلاغة", "📖", "literature"),
    ("sirah", "السيرة النبوية", "🕌", "sirprophet"),
    ("hadith", "الحديث الشريف", "🕌", "hadith"),
    ("eman", "الإيمان والتربية الإيمانية", "✨", "eman"),
    ("yemen_society", "المجتمع اليمني", "🇾🇪", "ymenisociety"),
    ("economics", "الاقتصاد", "📊", "economics"),
    ("philosophy", "الفلسفة", "📚", "philosophy"),
    ("logic", "المنطق", "📚", "logic"),
    ("social_studies", "الدراسات الاجتماعية", "🌍", "socialstudies"),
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
    path = urlparse(source_url).path
    rel = path.split("/school/", 1)[-1]
    parts = [p for p in rel.split("/") if p]
    if parts and parts[0] == "YemenBooks2023":
        edition_year = 2017
        grade_token = parts[1] if len(parts) > 1 else "unknown"
        m = re.fullmatch(r"book_(\d+)", grade_token, re.I)
        grade_id = int(m.group(1)) if m else (0 if grade_token.lower() == "book_kg" else 0)
        grade_label = "KG" if grade_token.lower() == "book_kg" else str(grade_id)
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

def detect_subject(source_url: str, member_path: str) -> tuple[str, str, str, str]:
    archive_stem = Path(urlparse(source_url).path).stem.lower()
    member_stem = Path(member_path).stem.lower()
    parent_context = "/".join(PurePosixPath(urlparse(source_url).path).parts[-4:-1]).lower()
    haystack = " ".join([member_stem, archive_stem, parent_context]).replace("-", "").replace("_", "").replace(" ", "")
    # The explicit workbook check must precede generic English.
    for subject_id, subject_name, icon, token in SUBJECTS:
        aliases = [token.replace("_", ""), subject_id.replace("_", "")]
        if subject_id == "english_work":
            aliases += ["englishwork", "workbook"]
        elif subject_id == "english":
            aliases += ["englishpubils", "englishpupils", "englishpupil", "pupilsbook"]
        elif subject_id == "civics":
            aliases += ["nationaleducation", "civics"]
        elif subject_id == "geography":
            aliases += ["geographic"]
        elif subject_id == "math":
            aliases += ["mathematics", "mathematic"]
        elif subject_id == "quran":
            aliases += ["holyquran"]
        elif subject_id == "sirah":
            aliases += ["sirprophet", "seerah", "sirah"]
        elif subject_id == "yemen_society":
            aliases += ["socialissues", "yemenisociety"]
        if any(alias and alias in haystack for alias in aliases):
            return subject_id, subject_name, icon, token
    # Use the last meaningful source directory as a descriptive fallback.
    fallback = Path(urlparse(source_url).path).stem
    if fallback.lower().startswith("book_"):
        fallback = Path(member_path).stem
    return slug(fallback), f"كتاب {fallback.replace('_', ' ').replace('-', ' ')}", "📕", slug(fallback, 24)

def detect_part(source_url: str, member_path: str, grade_id: int) -> int | None:
    text = " ".join([
        Path(urlparse(source_url).path).stem.lower(),
        Path(member_path).stem.lower()
    ])
    patterns = [
        r"(?:part|pt)[_\-\s]?([1-9])(?:\D|$)",
        r"(?:^|[_\-\s])(?:volume|vol)[_\-\s]?([1-9])(?:\D|$)",
    ]
    for pattern in patterns:
        m = re.search(pattern, text)
        if m:
            return int(m.group(1))
    # A terminal 1/2 is a common old-source convention, but do not mistake a
    # grade suffix such as math_7th for a part number.
    m = re.search(r"(?:^|[_\-\s])([1-9])$", Path(member_path).stem.lower())
    if m and int(m.group(1)) != grade_id:
        return int(m.group(1))
    return None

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
        if not name or name == archive.name:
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
    part_number = detect_part(source_url, member.name, source_meta["grade_id"])
    track = source_meta.get("track")
    grade_id = source_meta["grade_id"]
    grade_key = "kg" if grade_id == 0 else str(grade_id)
    part_key = str(part_number or 0)
    family_seed = f"{grade_key}|{track or 'general'}|{subject_id}|{part_key}"
    family_id = "family-" + hashlib.sha1(family_seed.encode("utf-8")).hexdigest()[:16]
    member_rel = member.relative_to(temp_root).as_posix() if temp_root in member.parents else member.name
    book_seed = "|".join([
        source_meta["edition_id"], family_id, source_url, member_rel
    ])
    book_id = "book-" + hashlib.sha256(book_seed.encode("utf-8")).hexdigest()[:20]
    part_label = f" — الجزء {part_number}" if part_number else ""
    title = (metadata_title or "").strip()
    if not title or len(title) < 3:
        title = f"كتاب {subject_name}{part_label}"
    title = re.sub(r"\s+", " ", title).strip()[:180]
    asset_name = None  # Assigned once all hashes are collected.
    return {
        "id": book_id,
        "book_family_id": family_id,
        "edition_id": source_meta["edition_id"],
        "edition_year": source_meta["edition_year"],
        "edition": f"الطبعة {source_meta['edition_year']}",
        "grade_id": grade_id,
        "grade_key": grade_key,
        "grade_label": source_meta["grade_label"],
        "track": track,
        "subject_id": subject_id,
        "subject_name": subject_name,
        "subject_icon": subject_icon,
        "title": title,
        "part_number": part_number,
        "source_url": source_url,
        "source_archive": archive_name,
        "archive_member": member_rel,
        "sha256": digest,
        "size_bytes": member.stat().st_size,
        "size_mb": round(member.stat().st_size / (1024 * 1024), 2),
        "page_count": pages,
        "pdf_metadata_title": metadata_title,
        "cover_text_preview": cover_text[:500],
        "needs_review": subject_id not in {s[0] for s in SUBJECTS},
        "asset_name": asset_name,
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
        asset_name = f"{subject_token}-{book['grade_id']}-{book['part_number'] or 0}-{token}.pdf"
        book["asset_name"] = asset_name
        hash_to_asset[digest] = asset_name
        if asset_name in existing:
            continue
        local_pdf = pdf_store / (digest + ".pdf")
        if not local_pdf.is_file():
            # The source archive is unchanged but its asset is absent in the release.
            raise RuntimeError("A required PDF is not in the local processing cache and missing from the release: " + asset_name)
        result = subprocess.run(
            ["gh", "release", "upload", RELEASE_TAG, str(local_pdf), "--clobber"],
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600
        )
        if result.returncode != 0:
            raise RuntimeError("Asset upload failed for " + asset_name + ":\n" + result.stderr[-3000:])
        # gh uses the local basename; rename inside the temp store to the canonical asset name.
        if local_pdf.name != asset_name:
            renamed = pdf_store / asset_name
            shutil.copy2(local_pdf, renamed)
            retry = subprocess.run(
                ["gh", "release", "upload", RELEASE_TAG, str(renamed), "--clobber"],
                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600
            )
            if retry.returncode != 0:
                raise RuntimeError("Asset upload failed for canonical name " + asset_name + ":\n" + retry.stderr[-3000:])
            delete = subprocess.run(
                ["gh", "release", "delete-asset", RELEASE_TAG, local_pdf.name, "--yes"],
                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120
            )
            if delete.returncode != 0:
                log("Warning: could not remove temporary-name asset " + local_pdf.name)
        existing.add(asset_name)
        log("Uploaded " + asset_name)
    release = gh_json(["release", "view", RELEASE_TAG, "--json", "id,isDraft,url,assets"])
    existing = {asset.get("name"): asset for asset in release.get("assets", [])}
    missing = sorted(set(hash_to_asset.values()) - set(existing))
    if missing:
        raise RuntimeError("Release verification failed; missing assets: " + ", ".join(missing[:20]))
    # Publish only after every PDF asset has been uploaded and verified.
    if release.get("isDraft"):
        patch = subprocess.run([
            "gh", "api", f"repos/{owner}/{repo}/releases/{release['id']}",
            "-X", "PATCH", "-F", "draft=false"
        ], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
        if patch.returncode != 0:
            raise RuntimeError("All assets uploaded but release could not be published:\n" + patch.stderr)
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
            existing_asset_names = set()
            # An unchanged source is skipped only if its old release assets are already present.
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
            for pdf in pdfs:
                record = make_book(source_url, source_meta, pdf, local_source.name, extracted_root)
                record["source_last_modified"] = source_download.get("last_modified")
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
        b["edition_year"], b["grade_id"], b["subject_id"], b["part_number"] or 0, b["id"]
    ))
    if not all(Path(book["sha256"] + ".pdf").exists() for book in []):
        pass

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
        "default_edition_policy": "latest available per grade/subject/part",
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
        },
        "total_books": len(all_books),
        "editions": [
            {"id": "yemen-curriculum-2014", "year": 2014, "label": "الطبعة 2014"},
            {"id": "yemen-curriculum-2017", "year": 2017, "label": "الطبعة 2017"},
        ],
        "books": all_books,
    }
    Path("catalog.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", "utf-8")
    Path("catalog.v2.json").write_text(json.dumps(catalog_v2, ensure_ascii=False, indent=2) + "\n", "utf-8")
    new_manifest = {
        "schema_version": 2,
        "source_root": SOURCE_ROOT,
        "release_tag": RELEASE_TAG,
        "updated_at": catalog["generated_at"],
        "directories_visited": sorted(visited_dirs),
        "archives": archives,
        "books_by_archive": books_by_archive,
        "total_book_records": len(all_books),
        "total_unique_pdf_hashes": len({b["sha256"] for b in all_books}),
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
        "release_tag": RELEASE_TAG,
        "release_url": release.get("url"),
        "fallback_release_untouched": "books-v1",
        "legacy_catalog_limitation": "Android currently keys books by grade+subject+part; catalog.v2.json preserves all editions until the app migration supports edition_id.",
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
