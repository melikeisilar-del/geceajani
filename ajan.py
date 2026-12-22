from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import html
import json
import os
import re
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


class _FihristParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.items: list[tuple[str, str]] = []
        self._item_depth = 0
        self._in_anchor = False
        self._href = ""
        self._text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_dict = {k.lower(): (v or "") for k, v in attrs}
        if tag.lower() == "div":
            classes = attr_dict.get("class", "").split()
            if self._item_depth > 0:
                self._item_depth += 1
            elif "fihrist-item" in classes:
                self._item_depth = 1
        elif tag.lower() == "a" and self._item_depth > 0:
            href = attr_dict.get("href", "").strip()
            if href:
                self._in_anchor = True
                self._href = href
                self._text_parts = []

    def handle_data(self, data: str) -> None:
        if self._in_anchor:
            self._text_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "a" and self._in_anchor:
            title = " ".join("".join(self._text_parts).split()).strip()
            title = re.sub(r"^[–—\-]+\s*", "", title).strip()
            if title and self._href:
                self.items.append((title, self._href))
            self._in_anchor = False
            self._href = ""
            self._text_parts = []
        elif t == "div" and self._item_depth > 0:
            self._item_depth -= 1


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self.chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript", "svg"):
            self._skip_depth += 1
        elif self._skip_depth == 0 and t in (
            "p",
            "br",
            "div",
            "li",
            "h1",
            "h2",
            "h3",
            "h4",
            "tr",
        ):
            self.chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self.chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript", "svg") and self._skip_depth > 0:
            self._skip_depth -= 1


def log(msg: str) -> None:
    print(msg, flush=True)


def clean_text(raw: str, max_len: int | None = None) -> str:
    if not raw:
        return ""
    unescaped = html.unescape(re.sub(r"<[^>]+>", " ", raw))
    normalized = " ".join(unescaped.split()).strip()
    if max_len is not None and len(normalized) > max_len:
        return normalized[:max_len].rstrip() + "..."
    return normalized


def decode_bytes(raw: bytes, preferred_encoding: str | None = None) -> str:
    candidates: list[str] = []
    if preferred_encoding:
        candidates.append(preferred_encoding)
    for enc in ("utf-8", "windows-1254"):
        if enc not in candidates:
            candidates.append(enc)
    for enc in candidates:
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def fetch_url_bytes(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: int = 30,
    retries: int = 2,
    retry_delay: float = 2.0,
) -> bytes:
    req_headers = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)
    last_err: Exception | None = None
    attempts = 1 + max(0, retries)
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(url, headers=req_headers, method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as exc:
            last_err = exc
            if attempt < attempts - 1:
                time.sleep(retry_delay)
    raise RuntimeError(f"İstek başarısız ({url}): {last_err}")


def read_interests(path: str = "ilgi_alanlari.txt") -> list[str]:
    log("İlgi alanları okunuyor...")
    if not os.path.exists(path):
        log("ilgi_alanlari.txt bulunamadı.")
        return []
    with open(path, "r", encoding="utf-8") as f:
        lines = [" ".join(line.strip().split()) for line in f]
    interests = [line for line in lines if line]
    log(f"{len(interests)} ilgi alanı okundu")
    return interests


def read_extra_feeds(path: str = "kaynaklar.txt") -> list[str]:
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        lines = [line.strip() for line in f]
    return [line for line in lines if line and not line.startswith("#")]


def parse_rss_items(xml_bytes: bytes, source_name: str, limit: int) -> list[dict[str, str]]:
    text = decode_bytes(xml_bytes, "utf-8")
    text = re.sub(r"^\ufeff", "", text).strip()
    root = ET.fromstring(text)
    items: list[dict[str, str]] = []

    rss_entries = root.findall("./channel/item")
    atom_entries = root.findall("{http://www.w3.org/2005/Atom}entry")

    if rss_entries:
        for elem in rss_entries[:limit]:
            title = clean_text(elem.findtext("title") or "")
            link = clean_text(elem.findtext("link") or "")
            pub_date = clean_text(
                elem.findtext("pubDate")
                or elem.findtext("{http://purl.org/dc/elements/1.1/}date")
                or ""
            )
            desc = clean_text(
                elem.findtext("description")
                or elem.findtext("{http://purl.org/dc/elements/1.1/}description")
                or "",
                max_len=200,
            )
            if title and link:
                items.append(
                    {
                        "title": title,
                        "link": link,
                        "date": pub_date,
                        "source": source_name,
                        "summary": desc,
                    }
                )
    elif atom_entries:
        for elem in atom_entries[:limit]:
            title = clean_text(elem.findtext("{http://www.w3.org/2005/Atom}title") or "")
            link = ""
            for link_el in elem.findall("{http://www.w3.org/2005/Atom}link"):
                href = (link_el.attrib.get("href") or "").strip()
                if href:
                    link = clean_text(href)
                    break
            pub_date = clean_text(
                elem.findtext("{http://www.w3.org/2005/Atom}updated")
                or elem.findtext("{http://www.w3.org/2005/Atom}published")
                or ""
            )
            desc = clean_text(
                elem.findtext("{http://www.w3.org/2005/Atom}summary")
                or elem.findtext("{http://www.w3.org/2005/Atom}content")
                or "",
                max_len=200,
            )
            if title and link:
                items.append(
                    {
                        "title": title,
                        "link": link,
                        "date": pub_date,
                        "source": source_name,
                        "summary": desc,
                    }
                )
    return items


def fetch_resmi_gazete(tr_now: datetime) -> tuple[list[dict[str, str]], str]:
    log("Resmî Gazete okunuyor...")
    date_str = tr_now.strftime("%Y-%m-%d")
    display_date = tr_now.strftime("%d.%m.%Y")
    url = f"https://www.resmigazete.gov.tr/fihrist?tarih={date_str}"
    try:
        raw = fetch_url_bytes(url, timeout=30, retries=2)
        html_text = decode_bytes(raw, "utf-8")
        parser = _FihristParser()
        parser.feed(html_text)
        items: list[dict[str, str]] = []
        for title, href in parser.items:
            if href.startswith("http://") or href.startswith("https://"):
                full_link = href
            elif href.startswith("/"):
                full_link = f"https://www.resmigazete.gov.tr{href}"
            else:
                full_link = f"https://www.resmigazete.gov.tr/{href}"
            items.append(
                {
                    "title": clean_text(title),
                    "link": full_link,
                    "date": display_date,
                    "source": "Resmî Gazete",
                    "summary": "",
                }
            )
        log(f"Resmî Gazete: {len(items)} madde alındı")
        return items, f"Resmî Gazete ({date_str}): {len(items)} madde"
    except Exception as exc:
        err_msg = f"Resmî Gazete ({date_str}) hatası: {exc}"
        log(err_msg)
        return [], err_msg


def fetch_ogm_rss() -> tuple[list[dict[str, str]], str]:
    log("OGM duyuru ve haberleri okunuyor...")
    url = "https://ogm.meb.gov.tr/meb_iys_dosyalar/xml/rss_duyurular.xml"
    try:
        raw = fetch_url_bytes(url, timeout=30, retries=2)
        items = parse_rss_items(raw, "OGM", limit=15)
        log(f"OGM: {len(items)} madde alındı")
        return items, f"OGM RSS: {len(items)} madde"
    except Exception as exc:
        err_msg = f"OGM RSS hatası: {exc}"
        log(err_msg)
        return [], err_msg


def fetch_google_news_for_interests(interests: list[str]) -> tuple[list[dict[str, str]], list[str]]:
    collected: list[dict[str, str]] = []
    statuses: list[str] = []
    for interest in interests:
        log(f"Google Haberler aranıyor: {interest}...")
        encoded_q = urllib.parse.quote_plus(interest)
        url = (
            f"https://news.google.com/rss/search?q={encoded_q}+when:1d"
            "&hl=tr&gl=TR&ceid=TR:tr"
        )
        try:
            raw = fetch_url_bytes(url, timeout=30, retries=2)
            items = parse_rss_items(raw, f"Google Haberler ({interest})", limit=5)
            collected.extend(items)
            log(f"Google Haberler [{interest}]: {len(items)} madde alındı")
            statuses.append(f"Google Haberler ({interest}): {len(items)} madde")
        except Exception as exc:
            err_msg = f"Google Haberler ({interest}) hatası: {exc}"
            log(err_msg)
            statuses.append(err_msg)
    return collected, statuses


def fetch_extra_rss_sources(urls: list[str]) -> tuple[list[dict[str, str]], list[str]]:
    collected: list[dict[str, str]] = []
    statuses: list[str] = []
    for feed_url in urls:
        log(f"Ek RSS kaynağı okunuyor: {feed_url}...")
        try:
            raw = fetch_url_bytes(feed_url, timeout=30, retries=2)
            items = parse_rss_items(raw, feed_url, limit=10)
            collected.extend(items)
            log(f"Ek RSS [{feed_url}]: {len(items)} madde alındı")
            statuses.append(f"RSS ({feed_url}): {len(items)} madde")
        except Exception as exc:
            err_msg = f"RSS ({feed_url}) hatası: {exc}"
            log(err_msg)
            statuses.append(err_msg)
    return collected, statuses


def fetch_seen_links_from_issues(repo: str, token: str) -> set[str]:
    seen: set[str] = set()
    if not repo or not token:
        return seen
    log("Son 7 issue bağlantıları kontrol ediliyor...")
    url = f"https://api.github.com/repos/{repo}/issues?state=all&per_page=7"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
    }
    try:
        raw = fetch_url_bytes(url, headers=headers, timeout=30, retries=2)
        data = json.loads(decode_bytes(raw, "utf-8"))
        if isinstance(data, list):
            for issue in data:
                if not isinstance(issue, dict):
                    continue
                body = issue.get("body") or ""
                for match in re.findall(r'https?://[^\s\)\]>"]+', body):
                    cleaned = match.rstrip(".,;:")
                    seen.add(cleaned)
        log(f"Önceki issue'lardan {len(seen)} bağlantı bulundu")
    except Exception as exc:
        log(f"Geçmiş issue okuma uyarısı: {exc}")
    return seen


def extract_json_array(raw_text: str) -> list[dict]:
    start = raw_text.find("[")
    if start == -1:
        raise ValueError("Yanıtta '[' bulunamadı")
    depth = 0
    in_string = False
    escape = False
    for idx in range(start, len(raw_text)):
        ch = raw_text[idx]
        if escape:
            escape = False
            continue
        if ch == "\\" and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                snippet = raw_text[start : idx + 1]
                parsed = json.loads(snippet)
                if not isinstance(parsed, list):
                    raise ValueError("JSON kök yapısı liste değil")
                return parsed
    raise ValueError("Yanıtta kapanan ']' bulunamadı")


def call_gemini_single_model(model: str, api_key: str, prompt: str) -> str:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    headers = {
        "x-goog-api-key": api_key,
        "Content-Type": "application/json",
    }
    payload = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode("utf-8")

    last_err: Exception | None = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=180) as resp:
                resp_bytes = resp.read()
            data = json.loads(decode_bytes(resp_bytes, "utf-8"))
            candidates = data.get("candidates") or []
            if not candidates:
                raise RuntimeError("Gemini yanıtında candidates boş")
            content = candidates[0].get("content") or {}
            parts = content.get("parts") or []
            texts = [p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text")]
            joined = "".join(texts).strip()
            if not joined:
                raise RuntimeError("Gemini yanıtında metin alanı boş")
            return joined
        except Exception as exc:
            last_err = exc
            if attempt < 2:
                log(f"Gemini ({model}) deneme {attempt + 1} başarısız ({exc}), 20 sn bekleniyor...")
                time.sleep(20)
    raise RuntimeError(f"Model {model} başarısız: {last_err}")


def call_gemini_with_fallback(
    api_key: str,
    primary_model: str,
    fallback_model: str,
    prompt: str,
) -> tuple[str, str]:
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY tanımlı değil")
    try:
        text = call_gemini_single_model(primary_model, api_key, prompt)
        return text, primary_model
    except Exception as primary_exc:
        if fallback_model and fallback_model != primary_model:
            log(f"Yedek modele geçiliyor: {fallback_model}...")
            try:
                text = call_gemini_single_model(fallback_model, api_key, prompt)
                return text, f"{fallback_model} (yedek; birincil hata: {primary_exc})"
            except Exception as fb_exc:
                raise RuntimeError(
                    f"Birincil ({primary_model}) hata: {primary_exc} | "
                    f"Yedek ({fallback_model}) hata: {fb_exc}"
                )
        raise


def fetch_page_excerpt(url: str, fallback_title: str, fallback_summary: str) -> str:
    try:
        raw = fetch_url_bytes(url, timeout=30, retries=2)
        preferred = "windows-1254" if "/eskiler/" in url else "utf-8"
        decoded = decode_bytes(raw, preferred)
        extractor = _TextExtractor()
        extractor.feed(decoded)
        plain = " ".join("".join(extractor.chunks).split()).strip()
        if plain:
            return plain[:1500]
    except Exception as exc:
        log(f"İçerik alınamadı ({url}): {exc}")
    parts = [p for p in (fallback_title, fallback_summary) if p]
    return " - ".join(parts)[:1500]


def create_github_issue(
    repo: str,
    owner: str,
    token: str,
    title: str,
    body: str,
) -> str | None:
    if not repo or not token:
        log("GITHUB_REPOSITORY veya GITHUB_TOKEN eksik; issue açılamadı.")
        return None
    log("GitHub issue açılıyor...")
    url = f"https://api.github.com/repos/{repo}/issues"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "Content-Type": "application/json",
    }
    payload_obj: dict = {
        "title": title,
        "body": body,
    }
    if owner:
        payload_obj["assignees"] = [owner]
    payload = json.dumps(payload_obj).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(decode_bytes(resp.read(), "utf-8"))
    issue_url = data.get("html_url")
    log(f"Issue açıldı: {issue_url}")
    return issue_url


def send_gmail_bulletin(
    gmail_address: str,
    app_password: str,
    subject: str,
    markdown_body: str,
    issue_url: str | None,
) -> None:
    if not gmail_address or not app_password:
        log("Gmail bilgileri tanımlı değil, e-posta adımı atlandı.")
        return
    clean_password = app_password.replace(" ", "").strip()
    if not clean_password:
        log("GMAIL_APP_PASSWORD boş, e-posta adımı atlandı.")
        return

    log("E-posta gönderiliyor...")
    plain_text = markdown_body
    if issue_url and issue_url not in plain_text:
        plain_text += f"\n\nGitHub Issue: {issue_url}"

    html_lines: list[str] = ["<html><body>"]
    for line in markdown_body.splitlines():
        s = line.strip()
        if not s:
            html_lines.append("<br>")
        elif s.startswith("### "):
            heading = html.escape(s[4:].strip())
            html_lines.append(f"<h3>{heading}</h3>")
        elif s.startswith("## "):
            heading = html.escape(s[3:].strip())
            html_lines.append(f"<h2>{heading}</h2>")
        else:
            item_match = re.match(r"^\*\s*\*\[(.+?)\]\((https?://[^\s\)]+)\)\*(.*)$", s)
            if item_match:
                t_txt = html.escape(item_match.group(1))
                href = html.escape(item_match.group(2))
                tail = html.escape(item_match.group(3))
                html_lines.append(
                    f'<p><strong><a href="{href}">{t_txt}</a></strong>{tail}</p>'
                )
            else:
                escaped = html.escape(s)
                escaped = re.sub(
                    r"\[([^\]]+)\]\((https?://[^\s\)]+)\)",
                    r'<a href="\2">\1</a>',
                    escaped,
                )
                html_lines.append(f"<p>{escaped}</p>")

    if issue_url:
        safe_issue = html.escape(issue_url)
        html_lines.append(
            f'<hr><p>GitHub Issue bağlantısı: <a href="{safe_issue}">{safe_issue}</a></p>'
        )
    html_lines.append("</body></html>")
    html_body = "".join(html_lines)

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = gmail_address
    msg["To"] = gmail_address
    msg.attach(MIMEText(plain_text, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as server:
            server.login(gmail_address, clean_password)
            server.sendmail(gmail_address, [gmail_address], msg.as_string())
        log("E-posta başarıyla gönderildi.")
    except Exception as exc:
        log(f"E-posta gönderilemedi: {exc}")


def main() -> None:
    tr_tz = timezone(timedelta(hours=3))
    tr_now = datetime.now(tr_tz)
    date_dot = tr_now.strftime("%d.%m.%Y")

    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER", "").strip()
    github_token = os.environ.get("GITHUB_TOKEN", "").strip()
    gemini_api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    gemini_model = os.environ.get("GEMINI_MODEL", "gemini-4-hydrogen").strip() or "gemini-4-hydrogen"
    gemini_fallback = (
        os.environ.get("GEMINI_FALLBACK_MODEL", "gemini-3.8-flash").strip() or "gemini-3.8-flash"
    )
    gmail_address = os.environ.get("GMAIL_ADDRESS", "").strip()
    gmail_password = os.environ.get("GMAIL_APP_PASSWORD", "").strip()

    interests = read_interests("ilgi_alanlari.txt")
    extra_feeds = read_extra_feeds("kaynaklar.txt")

    source_statuses: list[str] = []
    raw_items: list[dict[str, str]] = []

    rg_items, rg_status = fetch_resmi_gazete(tr_now)
    source_statuses.append(rg_status)
    raw_items.extend(rg_items)

    ogm_items, ogm_status = fetch_ogm_rss()
    source_statuses.append(ogm_status)
    raw_items.extend(ogm_items)

    gn_items, gn_statuses = fetch_google_news_for_interests(interests)
    source_statuses.extend(gn_statuses)
    raw_items.extend(gn_items)

    if extra_feeds:
        ex_items, ex_statuses = fetch_extra_rss_sources(extra_feeds)
        source_statuses.extend(ex_statuses)
        raw_items.extend(ex_items)

    seen_links = fetch_seen_links_from_issues(repo, github_token)

    unique_items: list[dict[str, str]] = []
    batch_links: set[str] = set()
    for item in raw_items:
        link = item["link"].strip()
        if not link:
            continue
        if link in batch_links or link in seen_links:
            continue
        batch_links.add(link)
        unique_items.append(
            {
                "title": clean_text(item["title"]),
                "link": link,
                "date": clean_text(item["date"]),
                "source": clean_text(item["source"]),
                "summary": clean_text(item.get("summary", ""), max_len=200),
            }
        )
        if len(unique_items) >= 60:
            break

    log(f"Tekrarlar ayıklandıktan sonra {len(unique_items)} madde kaldı")

    status_section = "### Kaynak durumu\n" + "\n".join(f"- {s}" for s in source_statuses)

    if not unique_items or not interests:
        issue_title = f"Günlük bülten - {date_dot}"
        body_parts = []
        for interest in interests:
            body_parts.append(f"### {interest}\nBugün yeni bir şey yok.")
        if not body_parts:
            body_parts.append("Bugün listelenecek madde veya ilgi alanı bulunamadı.")
        body_parts.append(status_section)
        final_body = "\n\n".join(body_parts)
        issue_url = create_github_issue(repo, owner, github_token, issue_title, final_body)
        send_gmail_bulletin(gmail_address, gmail_password, issue_title, final_body, issue_url)
        return

    log("Gemini seçim yapıyor...")
    candidate_payload = [
        {
            "numara": idx + 1,
            "baslik": it["title"],
            "kaynak": it["source"],
            "tarih": it["date"],
            "kisa_aciklama": it["summary"],
        }
        for idx, it in enumerate(unique_items)
    ]
    selection_prompt = (
        "Aşağıdaki ilgi alanları ve numaralı haber/duyuru listesi verilmiştir.\n"
        "Her ilgi alanı için en ilgili en fazla 3 madde seç; tüm bültende toplamda en fazla 10 madde seç.\n"
        "Listede olmayan madde numarası uydurma. Yalnızca şu JSON dizisini döndür:\n"
        '[{"ilgi_alani": "...", "maddeler": [1, 2]}]\n\n'
        f"İlgi alanları:\n{json.dumps(interests, ensure_ascii=False)}\n\n"
        f"Maddeler:\n{json.dumps(candidate_payload, ensure_ascii=False)}"
    )

    try:
        sel_raw, sel_model_used = call_gemini_with_fallback(
            gemini_api_key, gemini_model, gemini_fallback, selection_prompt
        )
        selections = extract_json_array(sel_raw)
    except Exception as exc:
        log(f"Gemini seçim hatası: {exc}")
        err_title = "Gemini'ye ulaşılamadı"
        preview_lines = [
            f"{i + 1}. {it['title']} [{it['source']}] ({it['link']})"
            for i, it in enumerate(unique_items[:20])
        ]
        fallback_body = (
            f"**Hata mesajı:** {html.escape(str(exc))}\n\n"
            f"**Kullanılan model bilgisi:** {gemini_model} / {gemini_fallback}\n\n"
            f"{status_section}\n\n"
            "### Toplanan başlıklar (ilk 20)\n"
            + ("\n".join(preview_lines) if preview_lines else "Madde yok.")
        )
        issue_url = create_github_issue(repo, owner, github_token, err_title, fallback_body)
        send_gmail_bulletin(gmail_address, gmail_password, err_title, fallback_body, issue_url)
        return

    time.sleep(5)

    interest_to_indices: dict[str, list[int]] = {interest: [] for interest in interests}
    selected_indices_ordered: list[int] = []
    seen_selected: set[int] = set()

    for entry in selections:
        if not isinstance(entry, dict):
            continue
        area = str(entry.get("ilgi_alani") or "").strip()
        nums = entry.get("maddeler") or []
        if area not in interest_to_indices:
            matched = next(
                (k for k in interest_to_indices if k.lower() == area.lower()), None
            )
            area = matched or area
            if area not in interest_to_indices:
                interest_to_indices[area] = []
        if not isinstance(nums, list):
            continue
        for n in nums:
            if isinstance(n, bool) or not isinstance(n, (int, float)):
                continue
            idx = int(n) - 1
            if 0 <= idx < len(unique_items):
                if idx not in interest_to_indices[area] and len(interest_to_indices[area]) < 3:
                    interest_to_indices[area].append(idx)
                if idx not in seen_selected and len(selected_indices_ordered) < 10:
                    seen_selected.add(idx)
                    selected_indices_ordered.append(idx)

    if not selected_indices_ordered:
        issue_title = f"Günlük bülten - {date_dot}"
        empty_sections = [f"### {area}\nBugün yeni bir şey yok." for area in interests]
        final_body = "\n\n".join(
            empty_sections + [f"_Seçim modeli: {sel_model_used}_", status_section]
        )
        issue_url = create_github_issue(repo, owner, github_token, issue_title, final_body)
        send_gmail_bulletin(gmail_address, gmail_password, issue_title, final_body, issue_url)
        return

    log(f"Seçilen {len(selected_indices_ordered)} madde için sayfa içerikleri getiriliyor...")
    excerpts_by_index: dict[int, str] = {}
    for idx in selected_indices_ordered:
        item = unique_items[idx]
        excerpts_by_index[idx] = fetch_page_excerpt(
            item["link"], item["title"], item["summary"]
        )

    log("Gemini özet hazırlıyor...")
    grouped_for_prompt = []
    for area, idxs in interest_to_indices.items():
        chosen = []
        for idx in idxs:
            if idx in seen_selected:
                it = unique_items[idx]
                chosen.append(
                    {
                        "baslik": it["title"],
                        "baglanti": it["link"],
                        "kaynak": it["source"],
                        "tarih": it["date"],
                        "icerik_ozeti": excerpts_by_index.get(idx, it["summary"]),
                    }
                )
        grouped_for_prompt.append({"ilgi_alani": area, "maddeler": chosen})

    summary_prompt = (
        "Aşağıdaki gruplanmış haber ve duyuru verilerine dayanarak Türkçe bir günlük bülten yaz.\n"
        "Kurallar:\n"
        "1. Yalnızca verilen metinlere dayan, dışarıdan bilgi veya varsayım uydurma.\n"
        "2. Başlıkları ve bağlantıları aynen koru.\n"
        "3. Yabancı dildeki haberleri Türkçe özetle.\n"
        "4. Her ilgi alanı için '### <İlgi Alanı>' ara başlığı kullan.\n"
        "5. İçeriği olmayan ilgi alanı için tam olarak 'Bugün yeni bir şey yok.' yaz.\n"
        "6. Seçilen her maddeyi şu biçimde yaz:\n"
        "*[Başlık](bağlantı)* [Kaynak adı] · tarih\n"
        "Alt satırına 2-3 cümlelik Türkçe özet yaz; son cümle 'bu neden benim için önemli' sorusuna cevap versin.\n"
        "7. Yalnızca bülten Markdown metnini döndür.\n\n"
        f"Veri:\n{json.dumps(grouped_for_prompt, ensure_ascii=False)}"
    )

    issue_title = f"Günlük bülten - {date_dot}"
    try:
        bulletin_md, sum_model_used = call_gemini_with_fallback(
            gemini_api_key, gemini_model, gemini_fallback, summary_prompt
        )
        final_body = (
            f"{bulletin_md.strip()}\n\n"
            f"_Modeller: seçim={sel_model_used}, özet={sum_model_used}_\n\n"
            f"{status_section}"
        )
    except Exception as exc:
        log(f"Gemini özet hatası: {exc}")
        err_title = "Gemini'ye ulaşılamadı"
        preview_lines = [
            f"{i + 1}. {it['title']} [{it['source']}] ({it['link']})"
            for i, it in enumerate(unique_items[:20])
        ]
        final_body = (
            f"**Hata mesajı:** {html.escape(str(exc))}\n\n"
            f"**Seçim modeli:** {sel_model_used}\n\n"
            f"{status_section}\n\n"
            "### Toplanan başlıklar (ilk 20)\n"
            + ("\n".join(preview_lines) if preview_lines else "Madde yok.")
        )
        issue_title = err_title

    issue_url = create_github_issue(repo, owner, github_token, issue_title, final_body)
    send_gmail_bulletin(gmail_address, gmail_password, issue_title, final_body, issue_url)
    log("Gece ajanı tamamlandı.")


if __name__ == "__main__":
    main()
