"""Sending an email, by any SMTP server."""
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import parseaddr

from markdown_it import MarkdownIt

from . import config
from .i18n import t

MOST = 50  # recipients
# No HTML nor image from the text: the address of an image would tell someone else that the mail was opened, or more.
markdown = MarkdownIt("commonmark", {"html": False}).enable("table").disable("image")


def recipients(text: str) -> list[str]:
    """The addresses, separated by commas. ValueError when one cannot be written to."""
    parts = [part for part in re.split(r"[,;\n]", text) if part.strip()]
    found = list(dict.fromkeys(parseaddr(part)[1] for part in parts))
    if not found or any(a.count("@") != 1 or not all(a.split("@")) or not a.isprintable() or " " in a for a in found):
        raise ValueError(t("Not an email address: {value}", value=text.strip()[:100]))
    if len(found) > MOST:
        raise ValueError(t("{count} recipients at most.", count=MOST))
    if config.SMTP_ALLOWED and (refused := [a for a in found if not {a.casefold(), "@" + a.casefold().split("@")[1]} & config.SMTP_ALLOWED]):
        raise ValueError(t("Not in SMTP_ALLOWED: {names}", names=", ".join(refused)))
    return found


def compose(to: list[str], subject: str, text: str, key: str) -> EmailMessage:
    mail = EmailMessage()
    mail["From"], mail["To"], mail["Subject"] = config.SMTP_FROM, ", ".join(to), " ".join(subject.split())
    mail["Message-ID"] = f"<{key.replace(':', '.').replace('~', '.')}@{parseaddr(config.SMTP_FROM)[1].split('@')[-1]}>"
    mail.set_content(text)
    mail.add_alternative(f"""<html><head><style>table{{border-collapse:collapse}}td,th{{border:1px solid #ccc;padding:4px 8px;text-align:left}}</style></head>
<body style="font-family:system-ui,sans-serif;max-width:680px;line-height:1.5">{markdown.render(text)}</body></html>""", subtype="html")
    return mail


def connect(given=config) -> smtplib.SMTP:
    """given: other settings than those in use, to try them."""
    if given.SMTP_PORT == 465:
        return smtplib.SMTP_SSL(given.SMTP, given.SMTP_PORT, timeout=30, context=ssl.create_default_context())
    return smtplib.SMTP(given.SMTP, given.SMTP_PORT, timeout=30)


def sign_in(server: smtplib.SMTP, given=config) -> None:
    if given.SMTP_PORT != 465:
        server.ehlo()
        if server.has_extn("starttls"):
            server.starttls(context=ssl.create_default_context())
        elif given.SMTP_USERNAME:
            raise ValueError(t("This mail server does not encrypt: the password is not sent."))
    if given.SMTP_USERNAME:
        server.login(given.SMTP_USERNAME, given.SMTP_PASSWORD)


def send(server: smtplib.SMTP, mail: EmailMessage) -> None:
    with server:
        sign_in(server)
        if refused := server.send_message(mail):
            raise ValueError(t("Refused by the mail server: {names}", names=", ".join(refused)))
