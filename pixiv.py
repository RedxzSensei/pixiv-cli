#!/usr/bin/env python3
"""Pixiv Downloader CLI - interaktif dan tanpa dependensi eksternal.

Dukungan:
  - masukkan ID karya atau URL Pixiv secara langsung
  - beberapa ID/URL sekaligus
  - unduh semua halaman dari illustrasi multi-halaman
  - folder output yang tetap dan bisa diganti dari dalam CLI
  - unduhan atomik dengan file .part dankemudian dilanjuti
  - mode OAuth/App API opsional untuk karya R18/login-only

Usage:
  pixiv
  pixiv --login
  pixiv 123456
  pixiv 123456 https://www.pixiv.net/artworks/654321 -o /path/output
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import http.cookiejar
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, unquote, urlencode, urlsplit, urlunsplit
from urllib.request import (
    HTTPCookieProcessor,
    HTTPRedirectHandler,
    Request,
    build_opener,
    urlopen,
)


APP_NAME = "pixiv-cli"
VERSION = "1.3.2"
USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
)
ILLUST_API = "https://www.pixiv.net/ajax/illust/{artwork_id}"
ARTWORK_PAGE = "https://www.pixiv.net/artworks/{artwork_id}"
APP_ILLUST_API = "https://app-api.pixiv.net/v1/illust/detail?illust_id={artwork_id}"
APP_API_REFERER = "https://app-api.pixiv.net/"
OAUTH_LOGIN_URL = "https://app-api.pixiv.net/web/v1/login"
OAUTH_AUTHORIZE_URL = "https://oauth.secure.pixiv.net/auth/authorize"
OAUTH_START_URL = "https://app-api.pixiv.net/web/v1/users/auth/pixiv/start"
OAUTH_TOKEN_URL = "https://oauth.secure.pixiv.net/auth/token"
OAUTH_REDIRECT_URI = "https://app-api.pixiv.net/web/v1/users/auth/pixiv/callback"
APP_USER_AGENT = "PixivAndroidApp/5.0.234 (Android 11; Pixel 5)"

# Client OAuth publik dari aplikasi Android Pixiv. Ini bukan kredensial akun
# pengguna dan dapat diganti melalui environment variable bila diperlukan.
PIXIV_CLIENT_ID = os.environ.get(
    "PIXIV_CLIENT_ID", "MOBrBDS8blbauoSck0ZfDbtuzpyT"
)
PIXIV_CLIENT_SECRET = os.environ.get(
    "PIXIV_CLIENT_SECRET", "lsACyCD94FhDUtGTXi3QzcFE2uU1hqtDaKeqrdwj"
)
RETRYABLE_HTTP_CODES = {408, 425, 429, 500, 502, 503, 504}


class PixivError(Exception):
    """Kesalahan umum yang aman ditampilkan ke pengguna."""


class InputError(PixivError):
    """Masalah pada input artwork dari pengguna."""


class ApiError(PixivError):
    """Kesalahan saat mengambil metadata dari Pixiv."""


class ImageDownloadError(PixivError):
    """Kesalahan saat mengunduh gambar."""


class AuthError(PixivError):
    """Kesalahan autentikasi OAuth Pixiv."""


@dataclass
class Illustration:
    artwork_id: str
    title: str
    artist: str
    page_count: int
    page_urls: List[str]
    source_url: str
    image_referer: str = "https://www.pixiv.net/"
    is_login_only: bool = False


@dataclass
class DownloadResult:
    artwork_id: str
    title: str
    page_number: int
    page_count: int
    path: Optional[Path]
    skipped: bool = False
    error: Optional[str] = None


class Theme:
    """Warna ANSI ringan; otomatis nonaktif bila terminal tidak cocok."""

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def paint(self, text: str, code: str) -> str:
        if not self.enabled:
            return text
        return "\033[{}m{}\033[0m".format(code, text)

    def dim(self, text: str) -> str:
        return self.paint(text, "2")

    def bold(self, text: str) -> str:
        return self.paint(text, "1")

    def cyan(self, text: str) -> str:
        return self.paint(text, "36")

    def green(self, text: str) -> str:
        return self.paint(text, "32")

    def yellow(self, text: str) -> str:
        return self.paint(text, "33")

    def red(self, text: str) -> str:
        return self.paint(text, "31")


class Progress:
    """Progress bar sederhana yang menulis ke stderr."""

    def __init__(self, enabled: bool, label: str) -> None:
        self.enabled = enabled
        self.label = label
        self.total: Optional[int] = None
        self.current = 0
        self.started = time.monotonic()
        self.last_draw = 0.0

    def set_total(self, total: Optional[int]) -> None:
        self.total = total
        self.draw(force=True)

    def update(self, amount: int) -> None:
        self.current += amount
        self.draw()

    def draw(self, force: bool = False) -> None:
        if not self.enabled:
            return
        now = time.monotonic()
        if not force and now - self.last_draw < 0.12:
            return
        self.last_draw = now
        elapsed = max(now - self.started, 0.001)
        speed = self.current / elapsed
        if self.total and self.total > 0:
            ratio = min(self.current / self.total, 1.0)
            filled = max(1, int(ratio * 24))
            bar = "█" * filled + "░" * (24 - filled)
            status = "{:>5.1f}% | {}/{} | {:.1f} MB/s".format(
                ratio * 100,
                format_bytes(self.current),
                format_bytes(self.total),
                speed / (1024 * 1024),
            )
        else:
            bar = "░" * 24
            status = "{} | {:.1f} MB/s".format(
                format_bytes(self.current), speed / (1024 * 1024)
            )
        sys.stderr.write("\r{} [{}] {}".format(self.label, bar, status))
        sys.stderr.flush()

    def clear(self) -> None:
        if self.enabled:
            sys.stderr.write("\r" + " " * 100 + "\r")
            sys.stderr.flush()


def format_bytes(value: int) -> str:
    size = float(max(value, 0))
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return "{:.1f} {}".format(size, unit)
        size /= 1024
    return "{:.1f} GB".format(size)


def sanitize_filename(value: str, max_length: int = 110) -> str:
    """Jadikan judul aman untuk filesystem Android/Linux tanpa membuang Unicode."""

    value = value.replace("\x00", "")
    value = re.sub(r"[\\/:*?\"<>|\r\n\t]", "_", value)
    value = re.sub(r"\s+", " ", value).strip(" .")
    if not value:
        value = "untitled"
    if len(value) > max_length:
        value = value[:max_length].rstrip(" .")
    return value


def config_file() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    if base:
        root = Path(base).expanduser()
    else:
        root = Path.home() / ".config"
    return root / APP_NAME / "config.json"


def auth_file() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    if base:
        root = Path(base).expanduser()
    else:
        root = Path.home() / ".config"
    return root / APP_NAME / "auth.json"


def load_saved_auth() -> Dict[str, object]:
    path = auth_file()
    try:
        with path.open("r", encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def save_saved_auth(data: Dict[str, object]) -> None:
    path = auth_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.chmod(str(temporary), 0o600)
        os.replace(str(temporary), str(path))
        os.chmod(str(path), 0o600)
    except OSError as exc:
        raise AuthError("Tidak dapat menyimpan token masuk: {}".format(exc)) from exc


def delete_saved_auth() -> bool:
    path = auth_file()
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise AuthError("Tidak dapat menghapus token masuk: {}".format(exc)) from exc


def load_config() -> Dict[str, object]:
    path = config_file()
    try:
        with path.open("r", encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def save_output_dir(output_dir: Path) -> None:
    path = config_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        config = load_config()
        config["output_dir"] = str(output_dir)
        temporary = path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(config, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(str(temporary), str(path))
    except OSError:
        # CLI tetap harus berjalan walaupun config tidak bisa ditulis.
        pass


def default_output_dir() -> Path:
    shared_storage = Path("/storage/emulated/0")
    if shared_storage.is_dir():
        return shared_storage / "anime"
    return Path.home() / "Downloads" / "Pixiv"


def configured_output_dir() -> Path:
    env_value = os.environ.get("PIXIV_DOWNLOAD_DIR")
    if env_value:
        return Path(env_value).expanduser()
    saved = load_config().get("output_dir")
    if isinstance(saved, str) and saved.strip():
        return Path(saved).expanduser()
    return default_output_dir()


def normalize_output_dir(raw: str) -> Path:
    raw = raw.strip().strip("'\"")
    if not raw:
        raise InputError("Folder unduhan tidak boleh kosong.")
    expanded = Path(os.path.expandvars(raw)).expanduser()
    if not expanded.is_absolute():
        expanded = Path.cwd() / expanded
    try:
        expanded.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise InputError(
            "Tidak bisa membuat folder {!s}: {}".format(expanded, exc)
        ) from exc
    if not expanded.is_dir():
        raise InputError("Lokasi unduhan bukan folder: {}".format(expanded))
    return expanded.resolve()


_URL_ARTWORK_PATTERNS = (
    re.compile(r"pixiv\.net/(?:[a-z]{2}/)?artworks/(\d+)", re.IGNORECASE),
    re.compile(r"(?:^|/)artworks/(\d+)", re.IGNORECASE),
    re.compile(r"(?:[?&]|/)illust_id=(\d+)", re.IGNORECASE),
    re.compile(r"i\.pximg\.net/.*?/(\d+)_p\d+", re.IGNORECASE),
)
_PURE_NUMBER = re.compile(r"^\d{3,20}$")


def extract_artwork_ids(text: str) -> List[str]:
    """Ambil semua ID dari teks, URL, atau daftar yang dipisahkan spasi/koma."""

    found: List[str] = []
    seen = set()

    # Pecah input berdasarkan pemisah umum. URL tetap utuh karena tidak
    # mengandung spasi.
    tokens = re.split(r"[\s,;]+", text.strip())
    for token in tokens:
        token = token.strip().strip("'\"")
        if not token:
            continue

        matched_url_id = False
        for pattern in _URL_ARTWORK_PATTERNS:
            for match in pattern.finditer(token):
                artwork_id = match.group(1)
                matched_url_id = True
                if artwork_id not in seen:
                    seen.add(artwork_id)
                    found.append(artwork_id)

        # Angka di dalam URL tanggal/path tidak boleh dianggap ID karya.
        if not matched_url_id and _PURE_NUMBER.fullmatch(token):
            if token not in seen:
                seen.add(token)
                found.append(token)

    return found


def parse_artwork_ids(text: str) -> List[str]:
    artwork_ids = extract_artwork_ids(text)
    if not artwork_ids:
        raise InputError(
            "ID/URL tidak ditemukan. Contoh: 123456 atau "
            "https://www.pixiv.net/artworks/123456"
        )
    return artwork_ids


def derive_page_url(original_url: str, page_index: int) -> str:
    """Buat URL halaman berikutnya dari URL _p0 milik Pixiv."""

    if page_index == 0:
        return original_url
    parts = urlsplit(original_url)
    path, count = re.subn(
        r"(_p)\d+(?=\.[^./]+$)", r"\g<1>" + str(page_index), parts.path
    )
    if count == 0:
        return original_url
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


def image_extension(url: str) -> str:
    suffix = Path(unquote(urlsplit(url).path)).suffix.lower()
    if suffix in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif"}:
        return ".jpg" if suffix == ".jpeg" else suffix
    return ".jpg"


class _NoRedirectHandler(HTTPRedirectHandler):
    """Handler urllib yang tidak mengikuti redirect (kita baca Location)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class PixivAuth:
    """OAuth PKCE dan penyimpanan token penyegaran secara lokal."""

    def has_saved_auth(self) -> bool:
        saved = load_saved_auth()
        return bool(saved.get("refresh_token"))

    def status(self) -> str:
        saved = load_saved_auth()
        if not saved.get("refresh_token"):
            return "belum masuk (mode web tanpa akun)"
        user = saved.get("user_name") or "akun Pixiv"
        return "API OAuth aktif untuk {}".format(user)

    @staticmethod
    def _pkce_pair() -> Tuple[str, str]:
        verifier = secrets.token_urlsafe(48)
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        return verifier, challenge

    @staticmethod
    def _new_state() -> str:
        """State acak untuk mencocokkan callback dengan sesi login ini."""

        return secrets.token_urlsafe(16)

    @classmethod
    def _login_url(cls, challenge: str) -> str:
        """URL ``app-api /web/v1/login`` (titik awal alur app-api).

        Peramban yang membuka URL ini membuat kuki ``app_api_session_id``
        sendiri. Kuki itu dibutuhkan endpoint
        ``/users/auth/pixiv/start`` yang hanya menerima POST.
        """

        params = {
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "client": "pixiv-android",
        }
        return OAUTH_LOGIN_URL + "?" + urlencode(params)

    @classmethod
    def _authorize_url(cls, challenge: str, state: str) -> str:
        """URL ``oauth.secure.pixiv.net/auth/authorize`` untuk klien Android.

        Alur ini tidak memerlukan ``POST /users/auth/pixiv/start`` (endpoint itu
        hanya menerima POST dan membutuhkan cookie ``app_api_session_id`` yang
        tidak bisa dikirim dari form lokal). Server OAuth langsung mengarahkan
        ke accounts.pixiv.net untuk login, lalu mengembalikan authorization
        code ke ``OAUTH_REDIRECT_URI``.
        """

        params = {
            "client_id": PIXIV_CLIENT_ID,
            "redirect_uri": OAUTH_REDIRECT_URI,
            "response_type": "code",
            "scope": "",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        return OAUTH_AUTHORIZE_URL + "?" + urlencode(params)

    @staticmethod
    def _extract_state(raw: str) -> str:
        raw = raw.strip().strip("'\"")
        if not raw:
            return ""
        query = ""
        if "://" in raw:
            try:
                parts = urlsplit(raw)
            except ValueError:
                return ""
            query = parts.query or parts.fragment
        elif "?" in raw:
            query = raw.split("?", 1)[1]
        else:
            query = raw
        values = parse_qs(query)
        return (values.get("state", [""])[0] or "").strip()

    @staticmethod
    def _extract_code_checked(
        raw: str, expected_state: Optional[str] = None
    ) -> str:
        """Ambil kode otorisasi dan pastikan callback milik sesi ini."""

        text = (raw or "").strip()
        if not text:
            raise AuthError("Kode OAuth kosong.")
        if "code_challenge" in text:
            raise AuthError(
                "URL yang disalin adalah URL 'start' (code_challenge), bukan "
                "kode OAuth. Buka ulang URL authorize di atas, login, lalu "
                "salin URL callback yang mengandung 'code=' atau link "
                "'pixiv://account/login?code=...'."
            )
        if expected_state:
            state_value = PixivAuth._extract_state(text)
            if state_value and state_value != expected_state:
                print(
                    "Peringatan: state OAuth pada URL tidak sama dengan sesi "
                    "login ini; tetap mencoba pertukaran token."
                )
        try:
            return PixivAuth.extract_oauth_code(text)
        except AuthError as exc:
            raise AuthError(
                "{} Salin URL callback lengkap (mengandung 'code=') atau link "
                "'pixiv://account/login?code=...'.".format(exc)
            ) from exc

    @staticmethod
    def extract_oauth_code(raw: str) -> str:
        raw = raw.strip().strip("'\"")
        if not raw:
            raise AuthError("Kode OAuth kosong.")
        if "://" in raw:
            parts = urlsplit(raw)
            query = parts.query
            fragment = parts.fragment
        elif "?" in raw:
            query = raw.split("?", 1)[1]
            fragment = ""
        elif raw.startswith(("code=", "state=")):
            query = raw
            fragment = ""
        else:
            return raw
        values = parse_qs(query)
        if not values:
            values = parse_qs(fragment)
        code = values.get("code", [""])[0].strip()
        if not code:
            if "code_challenge" in raw:
                raise AuthError(
                    "URL 'start' (code_challenge) bukan kode OAuth. Salin URL "
                    "callback yang mengandung 'code=' atau link "
                    "'pixiv://account/login?code=...'."
                )
            raise AuthError(
                "Kode OAuth tidak ditemukan. Tempel seluruh URL callback "
                "atau nilai parameter 'code'."
            )
        return code

    @staticmethod
    def _is_oauth_callback_raw(raw: str) -> bool:
        raw = raw.strip().strip("'\"")
        if not raw:
            return False
        if "://" in raw:
            try:
                parts = urlsplit(raw)
            except ValueError:
                return False
            if parts.scheme == "pixiv" and parts.hostname == "account":
                return "/login" in parts.path
            host = parts.hostname or ""
            if host == "app-api.pixiv.net":
                return parts.path.endswith("/users/auth/pixiv/callback")
            if host == "accounts.pixiv.net":
                return parts.path == "/post-redirect"
            return False
        if raw.startswith(("code=", "state=")):
            return True
        if "?" in raw or " " in raw or "\n" in raw:
            return False
        return 16 <= len(raw) <= 1000

    def _post_token(self, form: Dict[str, str]) -> Dict[str, object]:
        data = urlencode(form).encode("utf-8")
        request = Request(
            OAUTH_TOKEN_URL,
            data=data,
            headers={
                "User-Agent": APP_USER_AGENT,
                "App-OS": "android",
                "App-OS-Version": "11",
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
        )
        try:
            with urlopen(request, timeout=30) as response:
                raw = response.read()
        except HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            message = "HTTP {}".format(exc.code)
            try:
                payload = json.loads(body)
                error = payload.get("error") if isinstance(payload, dict) else None
                if isinstance(error, dict):
                    message = str(error.get("message") or error.get("reason") or message)
                elif error:
                    message = str(error)
                    if error == "invalid_request" and form.get("grant_type") == "authorization_code":
                        message = (
                            "Kode otorisasi ditolak atau kedaluwarsa "
                            "(invalid_request). Mulai proses masuk dari awal."
                        )
                    elif error == "invalid_grant" and form.get("grant_type") == "refresh_token":
                        message = "Token penyegaran sudah tidak valid. Masuk kembali."
            except (ValueError, TypeError):
                pass
            detail = " ".join(body.split())
            if len(detail) > 240:
                detail = detail[:240] + "..."
            if detail and detail not in message:
                message = "{} [{}]".format(message, detail)
            raise AuthError("Gagal masuk ke Pixiv: " + message) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise AuthError("Tidak dapat menghubungi server OAuth Pixiv: {}".format(exc)) from exc

        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise AuthError("Respons OAuth Pixiv tidak valid.") from exc
        if not isinstance(payload, dict):
            raise AuthError("Format jawaban OAuth Pixiv tidak dikenali.")
        if payload.get("error"):
            message = str(payload.get("error_description") or payload.get("error"))
            raise AuthError("Gagal masuk ke Pixiv: " + message)
        if not payload.get("access_token") or not payload.get("refresh_token"):
            raise AuthError("Pixiv tidak memberikan token akses dan token penyegaran.")
        return payload

    def _create_app_api_session(
        self, challenge: str
    ) -> Tuple[str, str]:
        """Buat sesi app-api sendiri lalu jalankan ``POST /start``.

        Mengembalikan ``(authorize_url, cookie_header)``. Cookie ini yang
        membuat server menerbitkan authorization code untuk PKCE challenge
        kita; browser tidak perlu memiliki sesi app-api yang sama.
        """

        jar = http.cookiejar.CookieJar()
        opener = build_opener(HTTPCookieProcessor(jar), _NoRedirectHandler)
        headers = {
            "User-Agent": APP_USER_AGENT,
            "Accept": "*/*",
            "App-OS": "android",
            "App-OS-Version": "11",
        }
        try:
            opener.open(
                Request(self._login_url(challenge), headers=headers), timeout=30
            ).read()
        except HTTPError:
            pass
        except (URLError, TimeoutError, OSError) as exc:
            raise AuthError(
                "Tidak bisa menghubungi app-api.pixiv.net: {}".format(exc)
            ) from exc

        cookie_header = "; ".join(
            "{}={}".format(cookie.name, cookie.value) for cookie in jar
        )
        if not cookie_header:
            raise AuthError(
                "Server tidak memberikan sesi app-api; alur OAuth tidak bisa "
                "disiapkan."
            )
        params = {
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "client": "pixiv-android",
            "via": "login",
        }
        request = Request(
            OAUTH_START_URL + "?" + urlencode(params),
            data=b"",
            headers={
                "User-Agent": APP_USER_AGENT,
                "Cookie": cookie_header,
                "Content-Length": "0",
                "Accept": "*/*",
                "App-OS": "android",
                "App-OS-Version": "11",
            },
            method="POST",
        )
        try:
            with opener.open(request, timeout=30) as response:
                location = response.headers.get("Location") or ""
                status = response.status
        except HTTPError as exc:
            location = exc.headers.get("Location") or ""
            status = exc.code
        except (URLError, TimeoutError, OSError) as exc:
            raise AuthError(
                "Endpoint start app-api tidak bisa dihubungi: {}".format(exc)
            ) from exc
        if status not in (301, 302, 303, 307, 308) or not location:
            raise AuthError(
                "Server menolak permintaan start app-api (HTTP {}). Coba lagi "
                "beberapa saat lagi.".format(status)
            )
        return location, cookie_header

    def _exchange_code(
        self,
        code: str,
        verifier: str,
        redirect_uri: str = OAUTH_REDIRECT_URI,
    ) -> Dict[str, object]:
        """Tukar authorization code menjadi token.

        ``redirect_uri`` harus sama persis dengan yang dipakai saat meminta
        authorize. Kalau server menolak dengan ``invalid_request``, coba lagi
        dengan redirect URI alternatif yang dikenal Pixiv.
        """

        candidates: List[str] = [redirect_uri]
        for alternative in (
            OAUTH_REDIRECT_URI,
            "https://accounts.pixiv.net/post-redirect",
        ):
            if alternative not in candidates:
                candidates.append(alternative)
        last_error: Optional[AuthError] = None
        for candidate in candidates:
            try:
                return self._post_token(
                    {
                        "client_id": PIXIV_CLIENT_ID,
                        "client_secret": PIXIV_CLIENT_SECRET,
                        "code": code,
                        "code_verifier": verifier,
                        "grant_type": "authorization_code",
                        "include_policy": "true",
                        "redirect_uri": candidate,
                    }
                )
            except AuthError as exc:
                last_error = exc
                if "invalid_request" not in str(exc):
                    raise
        if last_error is not None:
            raise last_error
        raise AuthError("Gagal masuk ke Pixiv: server tidak memberikan jawaban berisi token.")

    def _save_token_payload(self, payload: Dict[str, object]) -> None:
        previous = load_saved_auth()
        try:
            expires_in = int(payload.get("expires_in") or 3600)
        except (TypeError, ValueError):
            expires_in = 3600
        user = payload.get("user")
        data: Dict[str, object] = {
            "access_token": str(payload.get("access_token") or ""),
            "refresh_token": str(payload.get("refresh_token") or ""),
            "expires_at": time.time() + expires_in,
        }
        if isinstance(user, dict):
            if user.get("name"):
                data["user_name"] = str(user.get("name"))
            if user.get("id"):
                data["user_id"] = str(user.get("id"))
        else:
            for key in ("user_name", "user_id"):
                if previous.get(key):
                    data[key] = previous[key]
        save_saved_auth(data)

    def refresh_access_token(self, refresh_token: Optional[str] = None) -> str:
        token = refresh_token
        if not token:
            token = load_saved_auth().get("refresh_token")
        if not isinstance(token, str) or not token:
            raise AuthError("Token penyegaran belum tersedia. Jalankan: pixiv --login")
        payload = self._post_token(
            {
                "client_id": PIXIV_CLIENT_ID,
                "client_secret": PIXIV_CLIENT_SECRET,
                "grant_type": "refresh_token",
                "include_policy": "true",
                "refresh_token": token,
            }
        )
        self._save_token_payload(payload)
        return str(payload["access_token"])

    def get_access_token(self, force_refresh: bool = False) -> str:
        saved = load_saved_auth()
        access = saved.get("access_token")
        expires_at = saved.get("expires_at")
        if (
            not force_refresh
            and isinstance(access, str)
            and access
            and isinstance(expires_at, (int, float))
            and float(expires_at) > time.time() + 60
        ):
            return access
        return self.refresh_access_token()

    @staticmethod
    def _open_external_url(url: str) -> bool:
        termux_open = shutil.which("termux-open-url")
        if termux_open:
            try:
                subprocess.Popen(
                    [termux_open, url],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return True
            except OSError:
                pass
        try:
            return bool(webbrowser.open(url))
        except Exception:
            return False

    @staticmethod
    def _clipboard_text() -> str:
        clipboard = shutil.which("termux-clipboard-get")
        if not clipboard:
            return ""
        try:
            result = subprocess.run(
                [clipboard],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=3,
                check=False,
                text=True,
            )
            return result.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""

    def _wait_for_clipboard_callback(
        self,
        timeout: float = 180.0,
        hint: Optional[Callable[[str], None]] = None,
    ) -> str:
        deadline = time.monotonic() + timeout
        hinted = False
        while time.monotonic() < deadline:
            raw = self._clipboard_text()
            if raw:
                if hint and not hinted and "code_challenge" in raw:
                    hinted = True
                    hint(raw)
                if self._is_oauth_callback_raw(raw):
                    try:
                        self.extract_oauth_code(raw)
                        return raw
                    except AuthError:
                        pass
            time.sleep(1)
        return ""

    @staticmethod
    def _clipboard_hint(raw: str) -> None:
        print(
            "\n[!] Papan klip berisi URL 'start' (code_challenge), bukan kode "
            "OAuth. Peramban berhenti di halaman app-api dan kuki sesi tidak "
            "ikut terkirim.\n"
            "    Solusi: jalankan 'pixiv --login-auto' (Chromium tanpa tampilan, "
            "tanpa peramban Android)."
        )

    @staticmethod
    def _post_redirect_target(raw: str) -> Optional[str]:
        """Ambil URL return_to dari halaman accounts.pixiv.net/post-redirect."""

        raw = raw.strip().strip("'\"")
        if "://" not in raw:
            return None
        try:
            parts = urlsplit(raw)
        except ValueError:
            return None
        if parts.hostname != "accounts.pixiv.net" or parts.path != "/post-redirect":
            return None
        values = parse_qs(parts.query)
        target = values.get("return_to", [""])[0]
        return target if target.startswith("https://app-api.pixiv.net/") else None

    def login_interactive(self) -> None:
        """Masuk manual: CLI siapkan sesi app-api, peramban hanya menyetujui."""

        verifier, challenge = self._pkce_pair()
        print("Menyiapkan sesi OAuth app-api...")
        try:
            authorize_url, _cookies = self._create_app_api_session(challenge)
        except AuthError as exc:
            raise AuthError(str(exc)) from exc

        print("\n=== Masuk ke Pixiv (PKCE, tanpa API pihak ketiga) ===")
        print("\n1. Buka URL berikut di peramban (Chrome Android/Labrador/PC):")
        print("   " + authorize_url)
        opened = self._open_external_url(authorize_url)
        if opened:
            print("   Peramban sudah dibuka secara otomatis.")
        else:
            print("   Salin URL tersebut ke peramban secara manual.")
        print("\n2. Masuk ke Pixiv di peramban tersebut.")
        print("   - Jika akun sudah tersimpan, pilih 'Lanjutkan dengan akun ini'")
        print("     ('Continue with current account' / 'このアカウントで続ける').")
        print("   - Jika muncul halaman persetujuan, pilih 'Izinkan' ('Allow' / '許可').")
        print("\n3. Setelah disetujui, peramban membuka:")
        print("   https://app-api.pixiv.net/web/v1/users/auth/pixiv/callback?code=...")
        print("   Halaman itu bisa menampilkan 'Invalid Request' (peramban tidak")
        print("   punya sesi app-api) - itu NORMAL. Kode OAuth tetap ada di URL!")
        print("   Salin URL lengkap dari bilah alamat (tekan lama -> 'Salin alamat').")
        print("   Kode berlaku sekitar 30 detik, jadi salin segera.")
        print("\n4. Tempel URL atau kode di bawah. Tekan Enter untuk menunggu")
        print("   callback di papan klip secara otomatis.")
        print("   (Peramban yang berhenti di 'accounts.pixiv.net/post-redirect'?")
        print("    Peramban tidak menyelesaikan langkah OAuth; pakai")
        print("    'pixiv --login-auto' yang memakai Chromium milik CLI.)")
        try:
            pasted = input(
                "Tempel URL/kode callback (Enter = tunggu papan klip): "
            ).strip()
        except (EOFError, KeyboardInterrupt) as exc:
            raise AuthError("Proses masuk dibatalkan.") from exc

        if not pasted:
            print("Menunggu callback di papan klip (maksimal 3 menit)...")
            pasted = self._wait_for_clipboard_callback(
                180, hint=self._clipboard_hint
            )
            if not pasted:
                raise AuthError(
                    "Tautan callback tidak ditemukan di papan klip. Salin URL "
                    "callback lengkap (memuat 'code=') lalu ulangi '--login'."
                )

        code = self._extract_code_checked(pasted)
        payload = self._exchange_code(code, verifier)
        self._save_token_payload(payload)
        print("Berhasil masuk. Mode API/R18 kini aktif.")

    @staticmethod
    def _browser_paths() -> Tuple[Optional[str], Optional[str]]:
        prefix = os.environ.get("PREFIX")
        candidates_browser = [
            shutil.which("chromium"),
            shutil.which("chromium-browser"),
            shutil.which("google-chrome"),
            shutil.which("google-chrome-stable"),
        ]
        candidates_driver = [
            shutil.which("chromedriver"),
        ]
        if prefix:
            candidates_browser.append(str(Path(prefix) / "lib/chromium/chrome"))
            candidates_driver.append(str(Path(prefix) / "bin/chromedriver"))
        browser = next((path for path in candidates_browser if path and Path(path).exists()), None)
        driver = next((path for path in candidates_driver if path and Path(path).exists()), None)
        return browser, driver

    def auto_login_interactive(self) -> None:
        """Masuk dengan Chromium tanpa tampilan dan tangkap callback pixiv://."""

        try:
            from selenium import webdriver
            from selenium.common.exceptions import TimeoutException
            from selenium.webdriver.chrome.options import Options
            from selenium.webdriver.chrome.service import Service
            from selenium.webdriver.common.by import By
        except ImportError as exc:
            raise AuthError(
                "Mode otomatis memerlukan Selenium. Pasang dengan perintah: pip install selenium"
            ) from exc

        browser_path, driver_path = self._browser_paths()
        if not browser_path or not driver_path:
            raise AuthError(
                "Chromium/ChromeDriver tidak ditemukan. Di Termux, jalankan: "
                "pkg install chromium"
            )

        print("\nPilih metode masuk:")
        print("  1) Pixiv ID + kata sandi")
        print("  2) Alamat e-mail + kode masuk dari Pixiv")
        choice = input("Metode [1]: ").strip() or "1"
        email_mode = choice.startswith("2")
        if email_mode:
            username = input("Alamat e-mail Pixiv: ").strip()
            password = ""
        else:
            username = input("Pixiv ID (bukan alamat e-mail): ").strip()
            password = getpass.getpass("Kata sandi Pixiv (tidak disimpan): ")
        if not username:
            raise AuthError("Nama pengguna atau alamat e-mail tidak boleh kosong.")
        if not email_mode and not password:
            raise AuthError("Kata sandi tidak boleh kosong.")

        verifier, challenge = self._pkce_pair()
        # Alur app-api: browser membuat sesi app_api_session_id sendiri, lalu
        # completing POST /users/auth/pixiv/start dari cookie browser.
        login_url = self._login_url(challenge)

        options = Options()
        options.binary_location = browser_path
        for argument in (
            "--headless=new",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--window-size=1280,900",
            "--lang=ja-JP",
            "--disable-ipv6",
        ):
            options.add_argument(argument)
        options.set_capability("goog:loggingPrefs", {"performance": "ALL"})

        print("Membuka peramban masuk tanpa tampilan...")
        driver = webdriver.Chrome(
            service=Service(driver_path, log_output=os.devnull), options=options
        )

        def visible_element(selectors: Sequence[str], timeout: float = 15.0):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                for selector in selectors:
                    try:
                        for element in driver.find_elements(By.CSS_SELECTOR, selector):
                            if element.is_displayed():
                                return element
                    except Exception:
                        pass
                time.sleep(0.25)
            return None

        def find_button(
            needles: Sequence[str], enabled_only: bool = False
        ) -> Optional[object]:
            for button in driver.find_elements(By.CSS_SELECTOR, "button"):
                try:
                    label = (button.text or "").strip().lower()
                    enabled = button.is_enabled()
                except Exception:
                    label = ""
                    enabled = False
                if (
                    any(needle.lower() in label for needle in needles)
                    and (enabled or not enabled_only)
                ):
                    return button
            return None

        def click_button(needles: Sequence[str]) -> bool:
            button = find_button(needles)
            if button is None:
                return False
            try:
                driver.execute_script("arguments[0].click()", button)
            except Exception:
                try:
                    button.click()
                except Exception:
                    pass
            return True

        def captcha_challenge_visible() -> bool:
            try:
                for frame in driver.find_elements(By.TAG_NAME, "iframe"):
                    src = (frame.get_attribute("src") or "").lower()
                    if "/recaptcha/" in src and "/bframe" in src:
                        return True
            except Exception:
                pass
            text = body_text()
            return any(
                marker in text
                for marker in (
                    "complete the recaptcha verification",
                    "complete your recaptcha verification",
                    "recaptcha verification required",
                    "reCAPTCHA認証を完了",
                )
            )

        def body_text() -> str:
            try:
                return (driver.find_element(By.TAG_NAME, "body").text or "").lower()
            except Exception:
                return ""

        def account_setup_required() -> bool:
            current_url = (driver.current_url or "").lower()
            if any(
                marker in current_url
                for marker in (
                    "/pixiv-id/change",
                    "/password/change",
                    "/provisional-accounts",
                )
            ):
                return True
            text = body_text()
            return any(
                marker in text
                for marker in (
                    "set a new pixiv id",
                    "change your pixiv id",
                    "change your username",
                    "create a pixiv id",
                    "pixiv id and password",
                    "新しいpixiv id",
                    "pixiv idとパスワード",
                    "pixiv idの設定",
                )
            )

        def capture_auth_code() -> str:
            candidates = []
            try:
                current = driver.current_url or ""
            except Exception:
                current = ""
            if current:
                candidates.append(current)
            try:
                logs = driver.get_log("performance")
            except Exception:
                logs = []
            for row in logs:
                try:
                    outer = json.loads(row.get("message", "{}"))
                    message = outer.get("message", {})
                    if message.get("method") != "Network.requestWillBeSent":
                        continue
                    params = message.get("params", {})
                    request = params.get("request", {})
                    candidate = request.get("url") or params.get("documentURL") or ""
                    if candidate.startswith("pixiv://") or "code=" in candidate:
                        candidates.append(candidate)
                except (ValueError, TypeError, AttributeError):
                    continue
            for candidate in candidates:
                try:
                    return self.extract_oauth_code(candidate)
                except AuthError:
                    pass
            return ""

        def browser_cookies() -> List[dict]:
            try:
                return driver.execute_cdp_cmd(
                    "Network.getCookies",
                    {
                        "urls": [
                            "https://app-api.pixiv.net/",
                            "https://accounts.pixiv.net/",
                            "https://oauth.secure.pixiv.net/",
                        ]
                    },
                ).get("cookies", []) or []
            except Exception:
                return []

        def cookie_header(cookies: Sequence[dict]) -> str:
            return "; ".join(
                "{}={}".format(item.get("name"), item.get("value"))
                for item in cookies
                if item.get("name") and item.get("value")
            )

        def http_call(
            url: str,
            header: str,
            method: str = "GET",
            data: Optional[bytes] = None,
            extra: Optional[Dict[str, str]] = None,
        ):
            headers = {
                "User-Agent": APP_USER_AGENT,
                "Cookie": header,
                "Accept": "*/*",
            }
            if extra:
                headers.update(extra)
            request = Request(url, data=data, headers=headers, method=method)
            opener = build_opener(_NoRedirectHandler)
            try:
                with opener.open(request, timeout=30) as response:
                    return (
                        response.status,
                        response.headers.get("Location") or "",
                        response.read(),
                    )
            except HTTPError as exc:
                return (
                    exc.code,
                    exc.headers.get("Location") or "",
                    exc.read(),
                )
            except (URLError, TimeoutError, OSError):
                return 0, "", b""

        def start_authorize(header: str) -> str:
            """POST /start dengan cookie browser; kembalikan URL authorize."""

            params = {
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "client": "pixiv-android",
                "via": "login",
            }
            status, location, _ = http_call(
                OAUTH_START_URL + "?" + urlencode(params),
                header,
                method="POST",
                data=b"",
                extra={"Content-Length": "0"},
            )
            if status not in (301, 302, 303, 307, 308) or not location:
                return ""
            return location

        def complete_oauth_with_cookies() -> str:
            """Selesaikan handshake OAuth penuh memakai cookie browser.

            Browser hanya dipakai untuk login; setelah itu authorize ->
            callback -> pixiv:// diambil lewat HTTP biasa, sehingga tidak
            bergantung pada JS halaman post-redirect Pixiv.
            """

            header = cookie_header(browser_cookies())
            if not header:
                return ""
            authorize_url = start_authorize(header)
            if not authorize_url:
                return ""
            status, location, body = http_call(authorize_url, header)
            if status in (301, 302, 303, 307, 308) and location:
                if "code=" in location:
                    try:
                        return self.extract_oauth_code(location)
                    except AuthError:
                        pass
                if "app-api.pixiv.net" in location:
                    status2, location2, body2 = http_call(location, header)
                    text2 = body2.decode("utf-8", "replace")
                    for candidate in (location2, text2):
                        if "code=" in candidate:
                            try:
                                return self.extract_oauth_code(candidate)
                            except AuthError:
                                pass
                return ""
            if status == 200 and body:
                # Kemungkinan halaman persetujuan: buka di browser agar bisa
                # diklik, kode akan tertangkap dari performance log.
                try:
                    driver.get(authorize_url)
                except Exception:
                    pass
            return ""

        captured_code = ""
        try:
            driver.set_page_load_timeout(45)
            try:
                driver.get(login_url)
            except TimeoutException:
                # Pixiv dapat menahan page-load karena resource pihak ketiga;
                # DOM login tetap bisa digunakan.
                pass

            if email_mode:
                if not click_button(
                    ("log in with e-mail", "e-mailでログイン", "メールでログイン", "이메일")
                ):
                    raise AuthError(
                        "Tombol 'Log in with e-mail' tidak ditemukan di halaman "
                        "login Pixiv."
                    )
                mail_input = visible_element(
                    ("input[name='mail_address']", "input[type='email']"), 20
                )
                if mail_input is None:
                    raise AuthError("Kolom e-mail tidak ditemukan.")
                mail_input.clear()
                mail_input.send_keys(username)
                next_deadline = time.monotonic() + 20
                next_button = None
                while time.monotonic() < next_deadline:
                    next_button = find_button(
                        ("next", "next step", "続ける", "下一步", "다음"),
                        enabled_only=True,
                    )
                    if next_button is not None:
                        break
                    time.sleep(0.25)
                if next_button is None:
                    screenshot = Path.cwd() / "pixiv-login-recaptcha-required.png"
                    try:
                        driver.save_screenshot(str(screenshot))
                        print("Tangkapan layar: " + str(screenshot))
                    except Exception:
                        pass
                    raise AuthError(
                        "Pixiv meminta verifikasi reCAPTCHA sebelum mengirim kode "
                        "e-mail. Chromium tanpa tampilan tidak dapat menyelesaikan "
                        "tantangan gambar; gunakan 'pixiv --login' melalui peramban "
                        "Android."
                    )
                try:
                    driver.execute_script("arguments[0].click()", next_button)
                except Exception:
                    next_button.click()
                pin_input = visible_element(
                    (
                        "input[inputmode='numeric']",
                        "input[autocomplete='one-time-code']",
                        "input[name='pin']",
                    ),
                    30,
                )
                if pin_input is None:
                    raise AuthError(
                        "Kode e-mail tidak diminta. Periksa alamat e-mail atau "
                        "coba metode Pixiv ID dan kata sandi."
                    )
                email_code = input(
                    "Masukkan kode masuk yang dikirim Pixiv ke alamat e-mail: "
                ).strip()
                pin_input.clear()
                pin_input.send_keys(email_code)
                try:
                    pin_input.submit()
                except Exception:
                    driver.execute_script(
                        "arguments[0].form && arguments[0].form.submit()", pin_input
                    )
                print("Kode e-mail telah dikirim; menunggu callback...")
            else:
                username_input = visible_element(
                    ("input[autocomplete^='username']",), 30
                )
                password_input = visible_element(
                    ("input[autocomplete^='current-password']",), 10
                )
                if username_input is None or password_input is None:
                    raise AuthError(
                        "Formulir Pixiv ID dan kata sandi tidak ditemukan. URL: "
                        + str(driver.current_url)
                    )
                username_input.clear()
                username_input.send_keys(username)
                password_input.clear()
                password_input.send_keys(password)
                password = ""
                if not click_button(("log in", "ログイン", "登录", "로그인")):
                    try:
                        password_input.submit()
                    except Exception:
                        driver.execute_script(
                            "arguments[0].form && arguments[0].form.submit()",
                            password_input,
                        )
                print("Formulir masuk dikirim; menunggu callback...")

            two_factor_prompted = False
            account_continue_clicked = False
            consent_clicked = False
            app_api_start_done = False
            app_api_start_seen_at = 0.0
            deadline = time.monotonic() + 150
            while time.monotonic() < deadline and not captured_code:
                captured_code = capture_auth_code()
                if captured_code:
                    break

                try:
                    current_url = driver.current_url or ""
                except Exception:
                    current_url = ""

                if captcha_challenge_visible():
                    screenshot = Path.cwd() / "pixiv-login-recaptcha-required.png"
                    try:
                        driver.save_screenshot(str(screenshot))
                        print("Tangkapan layar: " + str(screenshot))
                    except Exception:
                        pass
                    raise AuthError(
                        "Pixiv meminta verifikasi reCAPTCHA. Chromium tanpa "
                        "tampilan tidak dapat menyelesaikan tantangan gambar; "
                        "gunakan 'pixiv --login' melalui peramban Android."
                    )

                if account_setup_required():
                    screenshot = Path.cwd() / "pixiv-account-setup-required.png"
                    try:
                        driver.save_screenshot(str(screenshot))
                        print("Tangkapan layar: " + str(screenshot))
                    except Exception:
                        pass
                    raise AuthError(
                        "Proses masuk berhenti di halaman pengaturan Pixiv ID/kata sandi. "
                        "Akun yang hanya memakai alamat e-mail perlu mengatur nama "
                        "pengguna atau Pixiv ID satu kali melalui peramban/aplikasi; "
                        "setelah itu, ulangi proses masuk dari CLI."
                    )

                # Login dengan akun yang sudah tersimpan dapat menampilkan
                # halaman "Continue with current account".
                if not account_continue_clicked:
                    account_continue_clicked = click_button(
                        (
                            "continue with current account",
                            "このアカウントで続ける",
                            "현재 계정으로 계속",
                        )
                    )

                # Halaman persetujuan OAuth (tombol Allow/許可) di server OAuth.
                if not consent_clicked and current_url.startswith(
                    "https://oauth.secure.pixiv.net/"
                ):
                    consent_clicked = click_button(
                        ("許可", "allow", "同意", "accept", "authorize")
                    )

                # Fallback: bila browser mendarat di halaman 'start' app-api
                # atau 'post-redirect', selesaikan POST-nya sendiri memakai
                # cookie browser (kita pegang Chromium yang sama). Beri jeda
                # supaya JS web Pixiv punya chance melakukan POST lebih dulu.
                if (
                    "/users/auth/pixiv/start" in current_url
                    or "/post-redirect" in current_url
                    or current_url.startswith(
                        "https://oauth.secure.pixiv.net/"
                    )
                ):
                    if not app_api_start_seen_at:
                        app_api_start_seen_at = time.monotonic()
                    if (
                        not app_api_start_done
                        and time.monotonic() - app_api_start_seen_at > 5
                    ):
                        app_api_start_done = True
                        code = complete_oauth_with_cookies()
                        if code:
                            captured_code = code
                            break
                        header = cookie_header(browser_cookies())
                        authorize_url = start_authorize(header) if header else ""
                        if authorize_url:
                            try:
                                driver.get(authorize_url)
                            except Exception:
                                pass
                            print("Melanjutkan alur OAuth app-api...")

                # Jika Pixiv meminta 2FA, minta kode dari authenticator user.
                try:
                    otp_inputs = driver.find_elements(
                        By.CSS_SELECTOR, "input[autocomplete='one-time-code']"
                    )
                    visible_otp = next(
                        (item for item in otp_inputs if item.is_displayed()), None
                    )
                except Exception:
                    visible_otp = None
                if visible_otp is not None and not two_factor_prompted:
                    two_factor_prompted = True
                    otp = input("Pixiv meminta kode 2FA: ").strip()
                    visible_otp.clear()
                    visible_otp.send_keys(otp)
                    try:
                        visible_otp.submit()
                    except Exception:
                        driver.execute_script(
                            "arguments[0].form && arguments[0].form.submit()",
                            visible_otp,
                        )

                time.sleep(0.5)

            if not captured_code:
                screenshot = Path.cwd() / "pixiv-login-timeout.png"
                try:
                    driver.save_screenshot(str(screenshot))
                    print("Tangkapan layar proses masuk: " + str(screenshot))
                except Exception:
                    pass
                raise AuthError(
                    "Callback OAuth tidak tertangkap. Mungkin ada CAPTCHA; "
                    "coba masuk manual dengan --login atau selesaikan CAPTCHA, "
                    "lalu ulangi."
                )
        finally:
            try:
                driver.quit()
            except Exception:
                pass

        payload = self._exchange_code(captured_code, verifier)
        self._save_token_payload(payload)
        print("Berhasil masuk secara otomatis. Mode API/R18 kini aktif.")

    def logout(self) -> bool:
        return delete_saved_auth()


class PixivClient:
    """Klien HTTP kecil untuk endpoint publik Pixiv dan CDN gambar."""

    def __init__(self, timeout: float = 30.0, retries: int = 3) -> None:
        self.timeout = timeout
        self.retries = max(1, retries)

    def _sleep_before_retry(self, attempt: int, retry_after: Optional[str] = None) -> None:
        delay = min(2 ** attempt, 8)
        if retry_after:
            try:
                delay = min(max(float(retry_after), 0.0), 30.0)
            except ValueError:
                pass
        time.sleep(delay)

    def fetch_illustration(self, artwork_id: str) -> Illustration:
        url = ILLUST_API.format(artwork_id=artwork_id)
        request = Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Referer": ARTWORK_PAGE.format(artwork_id=artwork_id),
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        last_error: Optional[Exception] = None

        for attempt in range(self.retries):
            try:
                with urlopen(request, timeout=self.timeout) as response:
                    raw = response.read()
                payload = json.loads(raw.decode("utf-8"))
                break
            except HTTPError as exc:
                last_error = exc
                if exc.code not in RETRYABLE_HTTP_CODES or attempt + 1 >= self.retries:
                    if exc.code == 403:
                        raise ApiError(
                            "Pixiv menolak akses metadata (403). Karya privat/R18, "
                            "pembatasan wilayah, atau perlindungan bot mungkin menjadi penyebab."
                        ) from exc
                    raise ApiError(
                        "Gagal mengambil metadata #{}: HTTP {}.".format(
                            artwork_id, exc.code
                        )
                    ) from exc
                self._sleep_before_retry(attempt, exc.headers.get("Retry-After"))
            except (URLError, TimeoutError, OSError) as exc:
                last_error = exc
                if attempt + 1 >= self.retries:
                    raise ApiError(
                        "Tidak dapat terhubung ke Pixiv untuk karya #{}: {}".format(
                            artwork_id, exc
                        )
                    ) from exc
                self._sleep_before_retry(attempt)
            except (UnicodeDecodeError, ValueError) as exc:
                raise ApiError(
                    "Respons metadata #{} bukan JSON yang valid.".format(artwork_id)
                ) from exc
        else:  # pragma: no cover
            raise ApiError("Gagal mengambil metadata #{}: {}".format(artwork_id, last_error))

        if not isinstance(payload, dict) or payload.get("error"):
            message = ""
            if isinstance(payload, dict):
                message = str(payload.get("message") or "")
            raise ApiError(
                "Pixiv tidak mengembalikan metadata #{}{}".format(
                    artwork_id, ": " + message if message else "."
                )
            )

        body = payload.get("body")
        if not isinstance(body, dict):
            raise ApiError("Format metadata #{} tidak dikenali.".format(artwork_id))

        urls = body.get("urls") or {}
        original = (
            urls.get("original")
            or urls.get("large")
            or urls.get("regular")
            or urls.get("small")
        )
        if not isinstance(original, str) or not original:
            raise ApiError("URL gambar untuk #{} tidak ditemukan.".format(artwork_id))

        try:
            page_count = max(1, int(body.get("pageCount") or 1))
        except (TypeError, ValueError):
            page_count = 1
        page_urls = [derive_page_url(original, index) for index in range(page_count)]

        return Illustration(
            artwork_id=str(body.get("id") or artwork_id),
            title=str(body.get("title") or body.get("illustTitle") or "untitled"),
            artist=str(body.get("userName") or "unknown"),
            page_count=page_count,
            page_urls=page_urls,
            source_url=ARTWORK_PAGE.format(artwork_id=artwork_id),
            is_login_only=bool(body.get("isLoginOnly")),
        )

    def download_image(
        self,
        image_url: str,
        artwork_id: str,
        output_dir: Path,
        title: str,
        page_number: int,
        page_count: int,
        progress_enabled: bool,
        referer: str = "https://www.pixiv.net/",
    ) -> Tuple[Path, bool]:
        """Unduh gambar ke .part lalu rename secara atomik.

        Return value adalah (path_final, skipped).
        """

        base = "{}_{}".format(artwork_id, sanitize_filename(title))
        if page_count > 1:
            base += "_p{:02d}".format(page_number)
        suffix = image_extension(image_url)
        destination = output_dir / (base + suffix)
        partial = output_dir / (destination.name + ".part")

        if destination.exists() and destination.stat().st_size > 0:
            return destination, True

        offset = partial.stat().st_size if partial.exists() else 0
        headers = {
            "User-Agent": APP_USER_AGENT if referer == APP_API_REFERER else USER_AGENT,
            "Referer": referer,
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        }
        if offset > 0:
            headers["Range"] = "bytes={}-".format(offset)

        request = Request(image_url, headers=headers)
        try:
            response = urlopen(request, timeout=self.timeout)
        except HTTPError as exc:
            if exc.code == 403:
                raise ImageDownloadError(
                    "Gambar ditolak (403). Karya R18, karya khusus akun, atau pembatasan "
                    "wilayah mungkin memerlukan login/kuki Pixiv."
                ) from exc
            raise ImageDownloadError(
                "Gagal membuka gambar: HTTP {}.".format(exc.code)
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ImageDownloadError("Tidak dapat terhubung ke CDN gambar: {}".format(exc)) from exc

        with response:
            status = getattr(response, "status", response.getcode())
            if offset > 0 and status != 206:
                # Server tidak memakai Range; mulai ulang dari awal.
                offset = 0
            content_length = response.headers.get("Content-Length")
            try:
                remaining = int(content_length) if content_length else None
            except ValueError:
                remaining = None
            total = (offset + remaining) if remaining is not None else None

            progress = Progress(progress_enabled, "Unduhan")
            progress.set_total(total)
            mode = "ab" if offset > 0 and status == 206 else "wb"
            try:
                with partial.open(mode) as handle:
                    while True:
                        chunk = response.read(256 * 1024)
                        if not chunk:
                            break
                        handle.write(chunk)
                        progress.update(len(chunk))
                    handle.flush()
                    os.fsync(handle.fileno())
            except KeyboardInterrupt:
                progress.clear()
                raise
            except OSError as exc:
                progress.clear()
                raise ImageDownloadError(
                    "Gagal menulis {}: {}".format(partial, exc)
                ) from exc
            progress.clear()

        if partial.stat().st_size == 0:
            raise ImageDownloadError("Server mengembalikan gambar kosong.")
        os.replace(str(partial), str(destination))
        return destination, False


class PixivApiClient(PixivClient):
    """Klien App API resmi yang memakai OAuth access token."""

    def __init__(self, auth: PixivAuth, timeout: float = 30.0, retries: int = 3) -> None:
        super().__init__(timeout=timeout, retries=retries)
        self.auth = auth

    def _fetch_api_payload(self, artwork_id: str) -> Dict[str, object]:
        url = APP_ILLUST_API.format(artwork_id=artwork_id)
        last_error: Optional[Exception] = None
        force_refresh = False

        for attempt in range(self.retries):
            try:
                access_token = self.auth.get_access_token(force_refresh=force_refresh)
                request = Request(
                    url,
                    headers={
                        "Authorization": "Bearer " + access_token,
                        "User-Agent": APP_USER_AGENT,
                        "App-OS": "android",
                        "App-OS-Version": "11",
                        "Accept": "application/json",
                    },
                )
                with urlopen(request, timeout=self.timeout) as response:
                    raw = response.read()
                payload = json.loads(raw.decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ApiError("Format API #{} tidak dikenali.".format(artwork_id))
                if payload.get("error"):
                    error = payload.get("error")
                    message = ""
                    if isinstance(error, dict):
                        message = str(error.get("message") or error.get("reason") or "")
                    else:
                        message = str(error)
                    raise ApiError(
                        "API Pixiv menolak #{}: {}".format(artwork_id, message or "kesalahan tidak diketahui")
                    )
                return payload
            except HTTPError as exc:
                last_error = exc
                if exc.code == 401 and not force_refresh:
                    force_refresh = True
                    continue
                body = exc.read().decode("utf-8", "replace")
                message = "HTTP {}".format(exc.code)
                try:
                    payload = json.loads(body)
                    error = payload.get("error") if isinstance(payload, dict) else None
                    if isinstance(error, dict):
                        message = str(error.get("message") or error.get("reason") or message)
                except (ValueError, TypeError):
                    pass
                if exc.code == 403:
                    message += " (akun mungkin belum cukup umur/region atau artwork tidak diizinkan)"
                raise ApiError("Gagal API #{}: {}".format(artwork_id, message)) from exc
            except AuthError:
                raise
            except (URLError, TimeoutError, OSError) as exc:
                last_error = exc
                if attempt + 1 >= self.retries:
                    raise ApiError(
                        "Tidak bisa terhubung ke App API Pixiv untuk #{}: {}".format(
                            artwork_id, exc
                        )
                    ) from exc
                self._sleep_before_retry(attempt)
            except (UnicodeDecodeError, ValueError) as exc:
                raise ApiError(
                    "Respons API #{} bukan JSON yang valid.".format(artwork_id)
                ) from exc
        raise ApiError("Gagal API #{}: {}".format(artwork_id, last_error))

    def fetch_illustration(self, artwork_id: str) -> Illustration:
        payload = self._fetch_api_payload(artwork_id)
        illust = payload.get("illust")
        if not isinstance(illust, dict):
            raise ApiError("Detail karya #{} tidak ditemukan di API.".format(artwork_id))

        try:
            page_count = max(1, int(illust.get("page_count") or 1))
        except (TypeError, ValueError):
            page_count = 1

        page_urls: List[str] = []
        meta_pages = illust.get("meta_pages")
        if isinstance(meta_pages, list):
            for page in meta_pages:
                if not isinstance(page, dict):
                    continue
                image_urls = page.get("image_urls")
                if not isinstance(image_urls, dict):
                    continue
                image_url = (
                    image_urls.get("original")
                    or image_urls.get("large")
                    or image_urls.get("medium")
                )
                if isinstance(image_url, str) and image_url:
                    page_urls.append(image_url)

        original = ""
        meta_single = illust.get("meta_single_page")
        if isinstance(meta_single, dict):
            candidate = meta_single.get("original_image_url")
            if isinstance(candidate, str):
                original = candidate
        if not original and page_urls:
            original = page_urls[0]
        if not original:
            image_urls = illust.get("image_urls")
            if isinstance(image_urls, dict):
                candidate = (
                    image_urls.get("original")
                    or image_urls.get("large")
                    or image_urls.get("medium")
                )
                if isinstance(candidate, str):
                    original = candidate

        if not original:
            raise ApiError("URL gambar API #{} tidak ditemukan.".format(artwork_id))
        if len(page_urls) < page_count:
            for index in range(len(page_urls), page_count):
                derived = derive_page_url(original, index)
                if derived not in page_urls:
                    page_urls.append(derived)
        if not page_urls:
            page_urls = [original]
        page_urls = page_urls[:page_count]

        user = illust.get("user")
        artist = "unknown"
        if isinstance(user, dict):
            artist = str(user.get("name") or user.get("account") or "unknown")

        return Illustration(
            artwork_id=str(illust.get("id") or artwork_id),
            title=str(illust.get("title") or "untitled"),
            artist=artist,
            page_count=page_count,
            page_urls=page_urls,
            source_url=ARTWORK_PAGE.format(artwork_id=artwork_id),
            image_referer=APP_API_REFERER,
            is_login_only=bool(illust.get("is_login_only")),
        )


class DownloadManager:
    def __init__(self, client: PixivClient, theme: Theme) -> None:
        self.client = client
        self.theme = theme

    def download_many(
        self, artwork_ids: Sequence[str], output_dir: Path
    ) -> Tuple[List[DownloadResult], int]:
        results: List[DownloadResult] = []
        failures = 0
        progress_enabled = sys.stderr.isatty()

        print(
            self.theme.bold("Folder unduhan: ")
            + self.theme.cyan(str(output_dir))
        )
        print(self.theme.dim("Mengambil {} karya...".format(len(artwork_ids))))

        for index, artwork_id in enumerate(artwork_ids, start=1):
            prefix = "[{}/{}]".format(index, len(artwork_ids))
            print("\n{} Mengambil metadata #{}...".format(prefix, artwork_id))
            try:
                illustration = self.client.fetch_illustration(artwork_id)
            except PixivError as exc:
                failures += 1
                message = str(exc)
                results.append(
                    DownloadResult(
                        artwork_id=artwork_id,
                        title="",
                        page_number=0,
                        page_count=0,
                        path=None,
                        error=message,
                    )
                )
                print(self.theme.red("  Gagal: ") + message)
                continue

            print(
                "  {} — {} ({} halaman)".format(
                    self.theme.bold(illustration.title),
                    illustration.artist,
                    illustration.page_count,
                )
            )
            if illustration.is_login_only:
                self.theme.yellow("  Catatan: karya ini hanya dapat diakses setelah masuk.")

            for page_number, image_url in enumerate(illustration.page_urls, start=1):
                try:
                    path, skipped = self.client.download_image(
                        image_url=image_url,
                        artwork_id=illustration.artwork_id,
                        output_dir=output_dir,
                        title=illustration.title,
                        page_number=page_number,
                        page_count=illustration.page_count,
                        progress_enabled=progress_enabled,
                        referer=illustration.image_referer,
                    )
                    if skipped:
                        print(
                            "  {} Sudah ada: {}".format(
                                self.theme.yellow("↷"), path.name
                            )
                        )
                    else:
                        print(
                            "  {} Tersimpan: {}".format(
                                self.theme.green("✓"), path
                            )
                        )
                    results.append(
                        DownloadResult(
                            artwork_id=illustration.artwork_id,
                            title=illustration.title,
                            page_number=page_number,
                            page_count=illustration.page_count,
                            path=path,
                            skipped=skipped,
                        )
                    )
                except PixivError as exc:
                    failures += 1
                    message = str(exc)
                    results.append(
                        DownloadResult(
                            artwork_id=illustration.artwork_id,
                            title=illustration.title,
                            page_number=page_number,
                            page_count=illustration.page_count,
                            path=None,
                            error=message,
                        )
                    )
                    print(self.theme.red("  Gagal: ") + message)

            # Hindarirate-limit saat mengunduh banyak karya.
            if index < len(artwork_ids):
                time.sleep(0.25)

        return results, failures


def select_client(
    auth: PixivAuth, auth_mode: str, timeout: float
) -> PixivClient:
    if auth_mode == "api":
        if not auth.has_saved_auth():
            raise AuthError(
                "Mode API membutuhkan login. Jalankan dulu: pixiv --login"
            )
        return PixivApiClient(auth=auth, timeout=timeout)
    if auth_mode == "auto" and auth.has_saved_auth():
        return PixivApiClient(auth=auth, timeout=timeout)
    return PixivClient(timeout=timeout)


def tips_lines() -> List[str]:
    return [
        "Tempel tautan Pixiv atau ID angka, lalu tekan Enter untuk mengunduh.",
        "Masukkan beberapa karya sekaligus: 123456 654321 atau pisahkan dengan koma.",
        "Aktifkan akses R18/API setelah masuk: ketik login atau jalankan pixiv --login.",
        "Ganti folder unduhan: ketik path /storage/emulated/0/anime.",
        "Lihat lokasi folder unduhan: ketik path.",
        "Perintah lainnya: help, tips, auth, logout, clear, exit (atau Ctrl+C)."
    ]


def print_tips(theme: Theme) -> None:
    print(theme.bold("\nKiat"))
    for tip in tips_lines():
        print("  • " + tip)


def print_banner(theme: Theme) -> None:
    print(theme.cyan(theme.bold("PENGUNDUH PIXIV")))
    print(theme.dim("Antarmuka interaktif • pengambilan data web + API OAuth • versi " + VERSION))


def interactive_loop(
    auth: PixivAuth, theme: Theme, timeout: float, auth_mode: str
) -> int:
    output_dir = configured_output_dir()
    client = select_client(auth, auth_mode, timeout)
    manager = DownloadManager(client, theme)

    print_banner(theme)
    print_tips(theme)
    print("\nFolder unduhan saat ini: " + theme.cyan(str(output_dir)))
    print("Status autentikasi: " + theme.cyan(auth.status()))

    while True:
        try:
            raw = input(theme.green("pixiv> ") + theme.dim("ID/tautan • path • help • exit "))
        except EOFError:
            print("\nSampai jumpa.")
            return 0

        command = raw.strip()
        if not command:
            continue

        lower = command.lower()
        if lower in {"exit", "quit", "q", "keluar"}:
            print("Sampai jumpa.")
            return 0
        if lower in {"help", "?"}:
            print_tips(theme)
            print(
                "\nPerintah: help | tips | login | auth | logout | "
                "path [folder] | clear | exit"
            )
            continue
        if lower in {"tips", "tip"}:
            print_tips(theme)
            continue
        if lower in {"login", "auth login", "oauth"}:
            try:
                auth.login_interactive()
                client = select_client(auth, auth_mode, timeout)
                manager = DownloadManager(client, theme)
            except (AuthError, KeyboardInterrupt) as exc:
                print(theme.red("Gagal masuk: ") + str(exc))
            continue
        if lower in {"auth", "status"}:
            print("Status autentikasi: " + theme.cyan(auth.status()))
            print("Klien: " + client.__class__.__name__)
            continue
        if lower in {"logout", "auth logout"}:
            try:
                removed = auth.logout()
                if auth_mode == "api":
                    auth_mode = "auto"
                client = select_client(auth, auth_mode, timeout)
                manager = DownloadManager(client, theme)
                print(
                    "Token masuk telah dihapus."
                    if removed
                    else "Tidak ada token masuk yang tersimpan."
                )
            except AuthError as exc:
                print(theme.red(str(exc)))
            continue
        if lower in {"clear", "cls"}:
            if sys.stdout.isatty():
                sys.stdout.write("\033[2J\033[H")
                sys.stdout.flush()
            print_banner(theme)
            continue
        if lower.split(None, 1)[0] in {"path", "out", "output", "folder"}:
            arguments = command.split(None, 1)
            if len(arguments) == 1:
                try:
                    candidate = input("Folder unduhan baru: ").strip()
                except EOFError:
                    candidate = ""
            else:
                candidate = arguments[1]
            if not candidate:
                print("Folder unduhan tidak diubah.")
                continue
            try:
                output_dir = normalize_output_dir(candidate)
                save_output_dir(output_dir)
            except InputError as exc:
                print(theme.red(str(exc)))
                continue
            print("Folder unduhan: " + theme.cyan(str(output_dir)))
            continue

        # Alias yang eksplisit, lalu input langsung.
        payload = command
        first_word = command.split(None, 1)[0].lower()
        if first_word in {"download", "get", "dl", "unduh"}:
            payload = command.split(None, 1)[1] if " " in command else ""
            if not payload:
                try:
                    payload = input("ID atau URL karya: ")
                except EOFError:
                    payload = ""

        try:
            artwork_ids = parse_artwork_ids(payload)
        except InputError as exc:
            print(theme.red(str(exc)))
            continue

        try:
            output_dir.mkdir(parents=True, exist_ok=True)
            _, failures = manager.download_many(artwork_ids, output_dir)
        except KeyboardInterrupt:
            print("\n" + theme.yellow("Dibatalkan. Unduhan akan dilanjutkan lain kali dari berkas .part."))
            return 130
        except OSError as exc:
            print(theme.red("Tidak dapat mengakses folder unduhan: " + str(exc)))
            continue

        if failures:
            print(
                theme.yellow(
                    "\nSelesai dengan {} kegagalan. Lihat pesan di atas.".format(failures)
                )
            )
        else:
            print(theme.green("\nSelesai. Semua berkas tersimpan di " + str(output_dir) + "."))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pixiv",
        add_help=False,
        description="Program CLI/TUI untuk mengunduh karya Pixiv tanpa paket tambahan.",
        epilog=(
            "Contoh: pixiv 123456 -o /storage/emulated/0/anime; "
            "CLI interaktif: pixiv"
        ),
    )
    parser.add_argument(
        "-h", "--help", action="help", help="Tampilkan bantuan ini lalu keluar."
    )
    parser.add_argument(
        "targets",
        nargs="*",
        help="ID atau URL Pixiv; beberapa ID dapat diberikan sekaligus.",
    )
    parser.add_argument(
        "-o",
        "--output",
        help="Folder unduhan (bawaan: dari pengaturan/variabel lingkungan).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="Batas waktu HTTP dalam detik (bawaan: 30).",
    )
    parser.add_argument(
        "--no-color", action="store_true", help="Matikan warna terminal."
    )
    parser.add_argument(
        "--tips", action="store_true", help="Tampilkan kiat lalu keluar."
    )
    auth_group = parser.add_mutually_exclusive_group()
    auth_group.add_argument(
        "--login",
        action="store_true",
        help="Masuk ke OAuth Pixiv untuk mengaktifkan akses R18/karya khusus akun.",
    )
    auth_group.add_argument(
        "--login-auto",
        action="store_true",
        help="Masuk otomatis melalui Chromium tanpa tampilan (e-mail/kata sandi tidak disimpan).",
    )
    auth_group.add_argument(
        "--logout",
        action="store_true",
        help="Hapus token OAuth yang tersimpan.",
    )
    parser.add_argument(
        "--auth-mode",
        choices=("auto", "api", "web"),
        default="auto",
        help="auto: gunakan API jika sudah masuk; api: wajib memakai API; web: tanpa login.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version="{} {}".format(APP_NAME, VERSION),
        help="Tampilkan versi program lalu keluar.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    color_enabled = (
        not args.no_color
        and sys.stdout.isatty()
        and os.environ.get("TERM", "") not in {"", "dumb"}
        and os.environ.get("NO_COLOR") is None
    )
    theme = Theme(color_enabled)

    if args.tips:
        print_tips(theme)
        return 0

    auth = PixivAuth()
    timeout = max(5.0, args.timeout)

    if args.login:
        try:
            auth.login_interactive()
        except AuthError as exc:
            print(theme.red("Gagal masuk: ") + str(exc), file=sys.stderr)
            return 2
        return 0

    if args.login_auto:
        try:
            auth.auto_login_interactive()
        except AuthError as exc:
            print(theme.red("Gagal masuk secara otomatis: ") + str(exc), file=sys.stderr)
            return 2
        return 0

    if args.logout:
        try:
            removed = auth.logout()
        except AuthError as exc:
            print(theme.red(str(exc)), file=sys.stderr)
            return 2
        print("Token masuk telah dihapus." if removed else "Tidak ada token masuk yang tersimpan.")
        return 0

    try:
        client = select_client(auth, args.auth_mode, timeout)
    except AuthError as exc:
        print(theme.red("Kesalahan: ") + str(exc), file=sys.stderr)
        return 2

    if args.targets:
        try:
            artwork_ids = parse_artwork_ids(" ".join(args.targets))
            output_dir = (
                normalize_output_dir(args.output)
                if args.output
                else configured_output_dir().expanduser()
            )
            output_dir.mkdir(parents=True, exist_ok=True)
        except (InputError, OSError) as exc:
            print(theme.red("Kesalahan: ") + str(exc), file=sys.stderr)
            return 2

        manager = DownloadManager(client, theme)
        try:
            _, failures = manager.download_many(artwork_ids, output_dir)
        except KeyboardInterrupt:
            print("\nDibatalkan. Unduhan akan dilanjutkan lain kali dari berkas .part.", file=sys.stderr)
            return 130
        return 1 if failures else 0

    return interactive_loop(auth, theme, timeout, args.auth_mode)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nSampai jumpa.", file=sys.stderr)
        raise SystemExit(130)
