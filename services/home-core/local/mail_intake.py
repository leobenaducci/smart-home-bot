"""Reading forwarded mail: whose it is, what to file, what to tell the model.

The household forwards its personal mailboxes to one address (the intake
mailbox), which used to be read by Paperless's own mail fetcher. The portal reads
it now (`_mail_intake_*` in app.py): attachments go to the owner's Paperless,
and the text goes to the owner's Alfred on the Private profile, so only the
house's own model ever reads it. Every message is deleted afterwards.

This module is the part with no I/O, so it can be tested against crafted mail
without an IMAP server, a Paperless or a model.

**Whose mail is it.** Each person lists their own addresses (the whitelist, by
household decision 2026-12-21). A message belongs to the person whose address
sent it -- somebody mailing a document to the intake by hand, which is what
Paperless's rules matched -- or to the person whose address it was delivered
to before it was forwarded. Anything else is nobody's, and is deleted unread:
the intake address is known to whoever has ever been sent a document from it,
and spam to it must not reach a model or the family's documents.

Evidence is taken most specific first. A forwarding header naming a person's
address (Gmail's X-Forwarded-For, Outlook's X-Forwarded-To) says whose mailbox
it came out of, so a mail from Mora that Tomi's Gmail forwarded is Tomi's. Then
the sender -- a document mailed in by hand. Then To and Cc, for a forwarder that
adds no header of its own. A forged From buys a stranger one document filed and
one read by a model that can only make reminders, which is no more than spam
reaching the person's real inbox gets.
"""

from __future__ import annotations

import email
import email.policy
import html
import re
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import getaddresses, parseaddr

# The headers a forwarded message carries its *original* delivery address in.
# To and Cc are what the sender wrote. X-Forwarded-For is Gmail's ("<from> <to>")
# and X-Forwarded-To Outlook's; Delivered-To and X-Original-To are what a
# receiving server recorded, and they are the intake address itself as often as
# not -- harmless, since nobody lists that as their own.
FORWARD_HEADERS = ("X-Forwarded-For", "X-Forwarded-To")
RECIPIENT_HEADERS = ("To", "Cc", "Delivered-To", "X-Original-To", "Resent-To")

# What is filed. A document a person would want back, not every part with a
# file name: Paperless rejects what it cannot read anyway, and a logo filed is
# a document somebody has to delete.
DOCUMENT_TYPES = {
    "application/pdf",
    "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.oasis.opendocument.text",
    "application/vnd.oasis.opendocument.spreadsheet",
    "image/jpeg", "image/png", "image/tiff", "image/webp", "image/heic",
}
# Smaller than this, an image is a logo, a signature or a tracking pixel. A
# photo of a receipt from a phone is hundreds of kilobytes.
MIN_IMAGE_BYTES = 30_000
# A signature or a letterhead made for print is far bigger than that, so an
# image that says what it is in its name is left out too. Only up to a size: a
# phone photo is megabytes, whatever somebody called it. A signed page or a
# contract is a document, and its name says so.
MAX_SIGNATURE_BYTES = 1_000_000
_SIGNATURE_NAME = re.compile(
    r"^(?:e?mail[\s_-]*)?(?:signature|logo)(?![a-z])"
    r"|^firma(?:[\s_-]*(?:mail|e-?mail|correo|\d+))*\.\w+$", re.I)
_SIGNED_DOCUMENT = re.compile(r"page|contract|signed|document|form|p[aá]gina|contrato", re.I)
MAX_ATTACHMENT_BYTES = 40_000_000
# What the model is shown of a body. A newsletter is tens of thousands of
# characters, and what decides a reminder is in the first screenful.
MAX_BODY_CHARS = 6000
# What the kept copy holds: the whole letter, short of a newsletter's tail.
MAX_KEPT_CHARS = 100_000

_ADDR_RE = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")


@dataclass
class Attachment:
    filename: str
    content_type: str
    data: bytes


@dataclass
class Mail:
    sender: str                 # the From address, lowercase
    sender_name: str
    subject: str
    date: str                   # the Date header as written
    recipients: list[str]       # To, Cc and what servers recorded delivering to
    body: str                   # plain text, cut to what the model is shown
    forwarded_by: list[str] = field(default_factory=list)   # forwarding headers
    attachments: list[Attachment] = field(default_factory=list)
    message_id: str = ""
    # What the original receiving server found: {'spf': 'pass', 'dmarc': 'fail', ...}
    auth: dict = field(default_factory=dict)
    # A spam filter on the way already called it spam.
    spam: bool = False
    # Where the links really go (the href, not the text shown), distinct domains.
    link_domains: list[str] = field(default_factory=list)
    full_body: str = ""          # the whole text, for the copy that is kept

    @property
    def forged(self) -> bool:
        """The sender's domain says this did not come from it."""
        return (self.auth.get('dmarc') == 'fail'
                or (self.auth.get('spf') in ('fail', 'softfail') and self.auth.get('dkim') != 'pass'))

    def auth_line(self) -> str:
        return ' '.join(f'{k}={v}' for k, v in self.auth.items()) or 'none recorded'


def parse(raw: bytes) -> Mail:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    name, sender = parseaddr(str(msg.get("From", "")))
    recipients = _addresses(msg, RECIPIENT_HEADERS)
    forwarded_by = _addresses(msg, FORWARD_HEADERS)
    return Mail(
        sender=sender.lower(),
        sender_name=name.strip(),
        subject=str(msg.get("Subject", "") or "").strip(),
        date=str(msg.get("Date", "") or "").strip(),
        recipients=recipients,
        forwarded_by=forwarded_by,
        body=(full := _body_text(msg))[:MAX_BODY_CHARS],
        full_body=full,
        attachments=_attachments(msg),
        message_id=str(msg.get("Message-ID", "") or "").strip(),
        auth=_auth_results(msg),
        spam=_flagged_spam(msg),
        link_domains=_link_domains(msg),
    )


def _addresses(msg: EmailMessage, headers) -> list[str]:
    out: list[str] = []
    for header in headers:
        for value in msg.get_all(header, []) or []:
            # X-Forwarded-For is two bare addresses, not an address list.
            for addr in _ADDR_RE.findall(str(value)):
                addr = addr.lower()
                if addr not in out:
                    out.append(addr)
    return out


def owner(mail: Mail, whitelist: dict[str, str]) -> tuple[str, str] | None:
    """(login, how) for the person this mail belongs to, or None.

    `whitelist` maps a lowercase address to the login id that listed it. `how`
    is "sent" when the person sent it (a document mailed in by hand) and
    "forwarded" when it reached them first.
    """
    for addr in mail.forwarded_by:
        if addr in whitelist:
            return whitelist[addr], "forwarded"
    if mail.sender in whitelist:
        return whitelist[mail.sender], "sent"
    for addr in mail.recipients:
        if addr in whitelist:
            return whitelist[addr], "forwarded"
    return None


# Gmail asks the receiving address to confirm before it forwards anything. The
# mail comes from Google, so no whitelist ever lists its sender -- and deleting
# it unread would leave forwarding switched off with nobody told why.
GMAIL_CONFIRM_SENDER = "forwarding-noreply@google.com"
_LINK_RE = re.compile(r"https://mail(?:-settings)?\.google\.com/mail/[^\s<>\"']+")


def gmail_confirmation(mail: Mail, whitelist: dict[str, str]) -> tuple[str, str, str] | None:
    """(login, gmail address, confirmation link) when this is Gmail asking to
    confirm forwarding from one of the household's own addresses."""
    if mail.sender != GMAIL_CONFIRM_SENDER:
        return None
    link = _LINK_RE.search(mail.body)
    if not link:
        return None
    for addr in _ADDR_RE.findall(mail.subject + "\n" + mail.body):
        addr = addr.lower()
        if addr in whitelist:
            return whitelist[addr], addr, link.group(0).rstrip(".,)")
    return None


# Who checked the sender, and what they found. Each server on the way adds a
# header at the *top*, so the bottom-most result is the original mailbox's
# verdict on the original sender -- the one that means something. The
# intake's own provider checking the forwarder (Gmail, which always passes)
# says nothing about who wrote the mail.
_AUTH_HEADERS = ("authentication-results", "arc-authentication-results")
_AUTH_RE = re.compile(r"\b(spf|dkim|dmarc)=([a-z]+)", re.I)


def _auth_results(msg: EmailMessage) -> dict:
    found: dict = {}
    values = [str(v) for k, v in msg.items() if k.lower() in _AUTH_HEADERS]
    for value in reversed(values):
        for method, result in _AUTH_RE.findall(value):
            found.setdefault(method.lower(), result.lower())
    return {k: found[k] for k in ("spf", "dkim", "dmarc") if k in found}


def _flagged_spam(msg: EmailMessage) -> bool:
    """A filter on the way already said spam: SpamAssassin's flag (what most
    hosting providers run) or Microsoft's spam confidence level, 5 and up."""
    if str(msg.get("X-Spam-Flag", "")).strip().upper() == "YES":
        return True
    if str(msg.get("X-Spam-Status", "")).strip().lower().startswith("yes"):
        return True
    scl = str(msg.get("X-MS-Exchange-Organization-SCL", "")).strip()
    m = re.search(r"\bSCL:(-?\d+)", str(msg.get("X-Forefront-Antispam-Report", "")))
    for value in (scl, m.group(1) if m else ""):
        if value.lstrip("-").isdigit() and int(value) >= 5:
            return True
    return False


_HREF_RE = re.compile(r"""href\s*=\s*["']?(https?://[^"'\s>]+)""", re.I)
_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.I)


def _link_domains(msg: EmailMessage) -> list[str]:
    out: list[str] = []
    for part in msg.walk():
        if part.get_content_type() not in ("text/html", "text/plain") or part.get_filename():
            continue
        try:
            text = part.get_content()
        except (LookupError, UnicodeDecodeError):
            continue
        urls = _HREF_RE.findall(text) if part.get_content_type() == "text/html" else _URL_RE.findall(text)
        for url in urls:
            host = re.sub(r"^https?://", "", url, flags=re.I).split("/")[0].split("?")[0]
            host = host.split("@")[-1].split(":")[0].lower()
            if host and host not in out:
                out.append(host)
    return out[:12]


def _body_text(msg: EmailMessage) -> str:
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        text = part.get_content()
    except (LookupError, UnicodeDecodeError):
        payload = part.get_payload(decode=True) or b""
        text = payload.decode("utf-8", "replace")
    if part.get_content_type() == "text/html":
        text = html_to_text(text)
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text).strip()
    return text[:MAX_KEPT_CHARS]


def html_to_text(markup: str) -> str:
    markup = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", " ", markup)
    markup = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d)>", "\n", markup)
    markup = re.sub(r"(?s)<[^>]+>", " ", markup)
    return html.unescape(markup)


def _is_signature(filename: str, size: int) -> bool:
    return (size <= MAX_SIGNATURE_BYTES and bool(_SIGNATURE_NAME.search(filename))
            and not _SIGNED_DOCUMENT.search(filename))


def _attachments(msg: EmailMessage) -> list[Attachment]:
    out = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        filename = part.get_filename()
        ctype = part.get_content_type()
        if not filename or ctype not in DOCUMENT_TYPES:
            continue
        data = part.get_payload(decode=True) or b""
        if not data or len(data) > MAX_ATTACHMENT_BYTES:
            continue
        if ctype.startswith("image/") and (
                len(data) < MIN_IMAGE_BYTES or _is_signature(filename, len(data))):
            continue
        out.append(Attachment(_safe_name(filename), ctype, data))
    return out


def password_candidates(login: str) -> list[str]:
    """What a sender is likely to have locked a person's PDF with.

    Banks and insurers lock a statement with the customer's ID number or a
    piece of it, and a login here is that number with its check character
    last: so the whole id, the id without that character, and the leading
    and trailing four to six digits of it, most likely first."""
    login = re.sub(r"[^0-9a-zA-Z]", "", login or "")
    if len(login) < 5:
        return []
    body, dv = login[:-1], login[-1]
    out = [body, login, f"{body}-{dv}", body[-4:], body[:4], login[-4:],
           body[-5:], body[-6:], body[:5], body[:6]]
    if dv.isalpha():
        out += [login.swapcase(), f"{body}-{dv.swapcase()}"]
    seen = []
    for c in out:
        if c and c not in seen:
            seen.append(c)
    return seen


def unlock_pdf(data: bytes, passwords: list[str]) -> tuple[bytes, bool]:
    """(the file to file, whether it is still locked).

    A PDF that opens without a password is returned as it came, even when
    it carries an owner password (printing or copying restricted): Paperless
    reads those. One that needs a password is rewritten without it when one
    of `passwords` opens it, so Paperless can read and search it."""
    if not data.startswith(b"%PDF"):
        return data, False
    try:
        from pypdf import PdfReader, PdfWriter
        import io
        reader = PdfReader(io.BytesIO(data))
        if not reader.is_encrypted:
            return data, False
        try:
            if reader.decrypt(""):
                return data, False
        except Exception:                                    # noqa: BLE001
            pass
        for pw in passwords:
            reader = PdfReader(io.BytesIO(data))
            try:
                if not reader.decrypt(pw):
                    continue
            except Exception:                                # noqa: BLE001 -- a bad try is not an answer
                continue
            out = io.BytesIO()
            PdfWriter(clone_from=reader).write(out)
            return out.getvalue(), False
        return data, True
    except Exception:                                        # noqa: BLE001 -- a damaged PDF is filed as it came
        return data, False


def _safe_name(name: str) -> str:
    name = re.sub(r"[\\/\x00-\x1f]", "_", name).strip() or "document"
    return name[:150]


def normalise_address(raw: str) -> str | None:
    """A whitelist entry as stored, or None when it is not one address."""
    found = getaddresses([raw or ""])
    addr = (found[0][1] if found else "").strip().lower()
    return addr if _ADDR_RE.fullmatch(addr) else None
