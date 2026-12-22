"""Forwarded mail: whose it is, what is filed, what is thrown away unread.

mail_intake.py decides, for every message reaching the household's intake
mailbox, which person it belongs to (or nobody -- deleted unread), which parts
are documents for Paperless, and what text the model is shown. Crafted mail,
invented people, no server.

    python test_mail_intake.py
"""
import io
import sys
from email.message import EmailMessage

from pypdf import PdfReader, PdfWriter

import mail_intake as mi

TOMI, MORA = '999000111', '999000222'
WHITELIST = {
    'tomi.casa@example.com': TOMI,
    'tomi@example.org': TOMI,
    'mora@example.net': MORA,
}
INTAKE = 'documentos@example.com'
PDF = b'%PDF-1.4\n' + b'x' * 5000
PHOTO = b'\xff\xd8\xff' + b'y' * 200_000
LOGO = b'\x89PNG' + b'z' * 900

failed = 0


def check(name, ok, why=''):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}    {name}" + (f' -- {why}' if why and not ok else ''))


def message(sender, to, subject='Factura', body='Adjunto la factura.', headers=None,
            parts=(), html=None):
    m = EmailMessage()
    m['From'] = sender
    m['To'] = to
    m['Subject'] = subject
    for k, v in (headers or {}).items():
        m[k] = v
    m.set_content(body)
    if html:
        m.add_alternative(html, subtype='html')
    for data, maintype, subtype, name, inline in parts:
        m.add_attachment(data, maintype=maintype, subtype=subtype, filename=name,
                         disposition='inline' if inline else 'attachment')
    return bytes(m)


def main():
    # Gmail forwarding: the original To is Tomi's, and Gmail says so itself.
    raw = message('Banco <avisos@banco.example>', 'tomi.casa@example.com',
                  headers={'X-Forwarded-For': f'tomi.casa@example.com {INTAKE}',
                           'Delivered-To': INTAKE},
                  parts=[(PDF, 'application', 'pdf', 'estado.pdf', False)])
    m = mi.parse(raw)
    check('a Gmail-forwarded mail is the forwarder\'s', mi.owner(m, WHITELIST) == (TOMI, 'forwarded'))
    check('its PDF is a document', [a.filename for a in m.attachments] == ['estado.pdf'])

    # A forwarder that adds no header: the original To decides.
    m = mi.parse(message('Colegio <info@colegio.example>', 'Mora <mora@example.net>',
                         headers={'Delivered-To': INTAKE}))
    check('no forwarding header: To decides', mi.owner(m, WHITELIST) == (MORA, 'forwarded'))

    # Mora writes to Tomi and Tomi's Gmail forwards it: it is Tomi's mail.
    m = mi.parse(message('mora@example.net', 'tomi@example.org',
                         headers={'X-Forwarded-For': f'tomi@example.org {INTAKE}'}))
    check('the forwarding header beats the sender', mi.owner(m, WHITELIST) == (TOMI, 'forwarded'))

    # A document mailed in by hand, as Paperless's rules used to match.
    m = mi.parse(message('Tomi <TOMI.CASA@example.com>', INTAKE, body='',
                         parts=[(PHOTO, 'image', 'jpeg', 'boleta.jpg', True)]))
    check('sent by hand: the sender\'s (case ignored)', mi.owner(m, WHITELIST) == (TOMI, 'sent'))
    check('an inline phone photo is still a document', [a.filename for a in m.attachments] == ['boleta.jpg'])

    # Nobody's: spam to the intake address, or a stranger copying it.
    m = mi.parse(message('promo@tienda.example', INTAKE, headers={'Cc': 'otro@example.com'}))
    check('a stranger to the intake is nobody\'s', mi.owner(m, WHITELIST) is None)

    # Logos and signatures are not documents; neither is a calendar file.
    m = mi.parse(message('mora@example.net', INTAKE, parts=[
        (LOGO, 'image', 'png', 'logo.png', True),
        (b'BEGIN:VCALENDAR', 'text', 'calendar', 'invite.ics', False),
        (PDF, 'application', 'pdf', 'contrato.pdf', False)]))
    check('a logo and an .ics are not filed', [a.filename for a in m.attachments] == ['contrato.pdf'])

    # A print-size signature is over the byte floor; its name gives it away. A
    # signed page, or a full phone photo, is kept whatever it is called.
    m = mi.parse(message('mora@example.net', INTAKE, parts=[
        (PHOTO, 'image', 'jpeg', 'signature_mora_perez.jpg', True),
        (PHOTO, 'image', 'jpeg', 'Firma correo.jpg', True),
        (PHOTO, 'image', 'png', 'logo-empresa.png', True),
        (PHOTO, 'image', 'jpeg', 'signature page.jpg', False),
        (PHOTO, 'image', 'jpeg', 'firma contrato.jpg', False),
        (PHOTO * 10, 'image', 'jpeg', 'signature.jpg', False)]))
    check('a big signature image is not filed, a signed page is',
          [a.filename for a in m.attachments] == ['signature page.jpg', 'firma contrato.jpg', 'signature.jpg'],
          str([a.filename for a in m.attachments]))

    # A file name cannot reach outside where it is written.
    m = mi.parse(message('mora@example.net', INTAKE,
                         parts=[(PDF, 'application', 'pdf', '../../etc/x.pdf', False)]))
    check('a file name loses its slashes', '/' not in m.attachments[0].filename)

    # HTML-only mail is read as text.
    m = EmailMessage()
    m['From'] = 'avisos@luz.example'
    m['To'] = 'mora@example.net'
    m['Subject'] = 'Corte programado'
    m.set_content('<html><style>p{}</style><p>Corte el <b>jueves 9</b></p><p>de 10 a 14</p></html>',
                  subtype='html')
    body = mi.parse(bytes(m)).body
    check('an HTML body becomes text', 'Corte el jueves 9' in body and '<' not in body and 'p{}' not in body,
          repr(body))

    # Gmail's confirmation comes from Google; it must reach its owner.
    link = 'https://mail-settings.google.com/mail/vf-%5BANGjdJ_abc%5D-xyz'
    m = mi.parse(message('Gmail Team <forwarding-noreply@google.com>', INTAKE,
                         subject='(#123) Gmail Forwarding Confirmation - Receive Mail from tomi.casa@example.com',
                         body=f'tomi.casa@example.com has requested to automatically forward mail '
                              f'to your email address {INTAKE}.\nTo allow, click:\n{link}\n'))
    check('Gmail\'s confirmation is found, with its owner and link',
          mi.gmail_confirmation(m, WHITELIST) == (TOMI, 'tomi.casa@example.com', link),
          repr(mi.gmail_confirmation(m, WHITELIST)))
    check('...and is nobody\'s by the whitelist alone', mi.owner(m, WHITELIST) is None)
    m = mi.parse(message('Gmail Team <forwarding-noreply@google.com>', INTAKE,
                         body=f'otro@example.com has requested ... {link}'))
    check('a confirmation for an address nobody listed is not passed on',
          mi.gmail_confirmation(m, WHITELIST) is None)

    # The whitelist stores one plain address.
    check('a whitelist entry is normalised', mi.normalise_address(' Tomi <Tomi@Example.COM> ') == 'tomi@example.com')
    check('a pattern is not an address', mi.normalise_address('*@example.com') is None)

    # The original server's verdict is the bottom-most one; the intake's own
    # provider checking the forwarder says nothing about who wrote it.
    m = mi.parse(message('Banco <avisos@banco-seguro.example>', 'tomi@example.org', headers={
        'Authentication-Results': 'mx.intake.example; spf=pass smtp.mailfrom=gmail.example; dkim=pass',
        'ARC-Authentication-Results': 'i=1; mx.gmail.example; spf=fail smtp.mailfrom=banco-seguro.example; '
                                      'dkim=none; dmarc=fail header.from=banco.example'}))
    check('the original server\'s checks are the ones kept',
          m.auth == {'spf': 'fail', 'dkim': 'none', 'dmarc': 'fail'}, str(m.auth))
    check('...and a failed DMARC reads as forged', m.forged)
    m = mi.parse(message('avisos@banco.example', 'tomi@example.org', headers={
        'Authentication-Results': 'mx.gmail.example; spf=pass; dkim=pass; dmarc=pass'}))
    check('a sender that passes is not forged', not m.forged and m.auth_line() == 'spf=pass dkim=pass dmarc=pass')

    # A spam filter on the way already decided.
    check('SpamAssassin\'s flag is spam', mi.parse(message('x@y.example', 'tomi@example.org',
          headers={'X-Spam-Flag': 'YES'})).spam)
    check('Microsoft\'s SCL 5+ is spam', mi.parse(message('x@y.example', 'tomi@example.org',
          headers={'X-Forefront-Antispam-Report': 'CIP:1.2.3.4;CTRY:;SCL:6;SRV:;'})).spam)
    check('SCL 1 is not', not mi.parse(message('x@y.example', 'tomi@example.org',
          headers={'X-MS-Exchange-Organization-SCL': '1'})).spam)

    # Where the links really go, not what they say.
    m = mi.parse(message('Banco <avisos@banco.example>', 'tomi@example.org', body='Ingrese a su cuenta',
                         html='<p><a href="https://banco-login.example.ru/verify?x=1">https://banco.example</a></p>'))
    check('a link\'s real domain is read from the href',
          'banco-login.example.ru' in m.link_domains, str(m.link_domains))

    # A long body is cut.
    m = mi.parse(message('mora@example.net', INTAKE, body='palabra ' * 5000))
    check('a long body is cut for the model', len(m.body) <= mi.MAX_BODY_CHARS)

    # Locked PDFs: a statement locked with a piece of the person's ID number.
    c = mi.password_candidates(TOMI)
    check('the id without its check digit is tried first', c[0] == '99900011', str(c))
    check('...the whole id and its last four digits too', {'999000111', '0011'} <= set(c), str(c))
    check('a check letter is tried in both cases', '12345678K' in mi.password_candidates('12345678k'))
    check('a login too short to be an id gives nothing', mi.password_candidates('ab') == [])
    plain = blank_pdf()
    check('an unlocked PDF is filed as it came', mi.unlock_pdf(plain, c) == (plain, False))
    restricted = blank_pdf(user='', owner='dueño')
    check('a PDF that only restricts printing is filed as it came',
          mi.unlock_pdf(restricted, c) == (restricted, False))
    for pw in ('0011', '99900011', '999000111'):
        out, still = mi.unlock_pdf(blank_pdf(user=pw), c)
        check(f'a PDF locked with {pw} is filed unlocked',
              not still and not PdfReader(io.BytesIO(out)).is_encrypted)
    locked = blank_pdf(user='otra-clave')
    check('one nothing opens is filed locked, and said', mi.unlock_pdf(locked, c) == (locked, True))
    check('a photo is not touched', mi.unlock_pdf(PHOTO, c) == (PHOTO, False))

    print('\nall checks passed' if not failed else f'\n{failed} failed')
    return 1 if failed else 0


def blank_pdf(user=None, owner=None):
    w = PdfWriter()
    w.add_blank_page(200, 200)
    if user is not None:
        w.encrypt(user_password=user, owner_password=owner or user, algorithm='AES-256')
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


if __name__ == '__main__':
    sys.exit(main())
