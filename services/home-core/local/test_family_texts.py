#!/usr/bin/env python3
"""What the family reads: through the catalogue, and in one Spanish.

Two things this portal kept growing back. A text written straight into a page,
which is English for a household that reads Spanish (or the other way round);
and Spanish that is "vos" on one screen, "tú" on the next and "usted" in the
notification. The household chose "tú" on 2026-12-24.

Neither check is a parser. Each looks for shapes that are nearly always the
mistake, and has a short list of the ones that are not, with the reason.

Run: python3 local/test_family_texts.py     (standard library only)
"""
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
I18N = next((p for p in (os.path.join(HERE, "i18n"), os.path.join(HERE, "..", "..", "..", "i18n"))
             if os.path.isdir(p)), None)
failures = []


def check(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + ("" if ok else f"  <- {detail}"))
    if not ok:
        failures.append(name)


# --- texts written into a page ------------------------------------------------
# The pages the family opens. stats, projects, credentials, mailboxes and studio
# are not here yet: their words are still in the templates.
PAGES = ("chat.html", "tasks.html", "grocery.html", "menu.html", "files.html", "login.html",
         "devices.html", "profiles.html", "dashboard.html", "_app_header.html", "_config_base.html",
         "_say_error.html")
WORD = r"[A-Za-zÁÉÍÓÚÑáéíóúñ¿¡]"
SHAPES = (
    # said to a person by a function that does nothing else
    ("a call", re.compile(r"\b(?:addHint|toast|alert|confirm|askText|say|showError)\(\s*(['\"`])(?=[^'\"`]*%s{2})" % WORD)),
    ("a label", re.compile(r"\.(?:textContent|innerText|title|placeholder|ariaLabel)\s*=\s*(['\"`])(?=[^'\"`]*%s{2})" % WORD)),
    ("an error", re.compile(r"new Error\(\s*(['\"`])(?=[A-ZÁÉÍÓÚ¿¡][^'\"`]*\s)")),
    ("a bare status", re.compile(r"(['\"`])(?:Error|HTTP):? ?\1\s*\+")),
    ("an attribute", re.compile(r"\s(?:title|placeholder|aria-label|alt)=(\")(?=[^\"{<]*%s{3})(?![^\"]*\{\{)" % WORD)),
)
TEXT_NODE = re.compile(r">([^<>{}]*%s{3}[^<>{}]*)<" % WORD)
NOT_WORDS = {
    # text on the line -> why it is not something to translate
    "Alfred": "the assistant's name, which the deployer writes",
    "WhatsApp": "a brand",
    "FAMILY.md": "a file's name",
}


def prose(html):
    """(the page without comments, the same without its scripts and styles)"""
    def blank(pattern, text):
        return re.sub(pattern, lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    html = blank(r"\{#.*?#\}", html)
    markup = blank(r"<!--.*?-->", blank(r"<(script|style)\b.*?</\1>", html))
    html = re.sub(r"(?m)(^|[\s;{}])//[^\n]*", r"\1", blank(r"<!--.*?-->|/\*.*?\*/", html))
    return html, markup


print("every text of a family page comes from the catalogue")
for page in PAGES:
    with open(os.path.join(HERE, "templates", page), encoding="utf-8") as f:
        full, markup = prose(f.read())
    found = []
    for kind, shape in SHAPES:
        for m in shape.finditer(full):
            said = full[m.start():full.find("\n", m.end())][:110]
            text = re.sub(r"\$\{[^}]*\}", "", full[m.end():].split(m.group(1), 1)[0]).strip()
            if not re.search(WORD + "{2}", text) and kind != "a bare status":
                continue            # a template string that only joins values
            if text not in NOT_WORDS:
                found.append(f"line {full.count(chr(10), 0, m.start()) + 1}, {kind}: {said}")
    markup = re.sub(r"\{%.*?%\}", "", markup, flags=re.S)
    for m in TEXT_NODE.finditer(markup):
        text = " ".join(m.group(1).split())
        if text not in NOT_WORDS and re.sub(r"[^\w]+", "", text) not in NOT_WORDS and "&" not in text[:1]:
            found.append(f"line {markup.count(chr(10), 0, m.start()) + 1}, between tags: {text[:90]}")
    check(page, not found, found)

# --- one Spanish ---------------------------------------------------------------
VOS = re.compile(r"""\b(?:
    vos | sos | vosotros | vosotras | vuestr\w+ | \w+(?:áis|éis)
  | (?:dale|vale)(?=[,.!]|$)
  # "tocá", "poné": the ones that cannot be a future or an "I did"
  | (?:mir|toc|prob|us|entr|cerr|borr|compr|prepar|esper|agreg|sac|deb|llam|mand|guard|cambi|fij|and|pas|dej|apag|activ|revis|
      busc|instal|pregunt|contest|cont|avis|cre|list|cancel|configur|gir|arrastr|peg|copi|anot|mostr|levant)á
  | (?:pon|ten|volv|hac|prend|corr|le|mov|escog|recog|aprend|v)é | ven[íi](?=\s+a\b) | decí | elegí
  # "decile", "fijate", "tocalo": tú carries an accent in all of these
  | (?:deci|escribi|pedi|pone|conta|avisa|pregunta|manda|agrega|saca|busca|pasa|deja|lee)(?:le|les|lo|la|me|nos)(?<!pasala)(?<!dejala)
  | (?:fija|acorda|conecta|registra|senta|queda|asegura|olvida|anima)te
  | (?:toca|mira|abri|proba|borra|guarda|usa|elegi|copia|pega|envia|cambia|apaga|prende|revisa)(?:lo|los|las)
)\b""", re.I | re.X)
# "tenés", "escribís", "querés"; "-rás" is mostly tú's future (podrás, verás).
ENDING = re.compile(r"\b\w+(?:ás|és|ís)\b", re.I)
FINE = {"más", "además", "demás", "atrás", "detrás", "jamás", "quizás", "estás", "vas", "das", "después", "través",
        "interés", "inglés", "francés", "portugués", "japonés", "país", "mes", "revés", "estrés", "cortés", "exprés",
        "compás", "arnés", "tomás", "nicolás", "andrés", "aprés", "ves", "irás", "serás", "darás"}
FUTURE = re.compile(r"(?:[aeií]|[bd]|er|or|ar)rás$")
VOS_RAS = {"mirás", "comprás", "entrás", "cerrás", "borrás", "esperás", "encontrás", "mostrás", "preparás", "tirás"}
USTED = re.compile(r"\busted\b|(?:^|[.!?:»)—]\s+)(?:Haga|Ingrese|Seleccione|Escriba|Presione|Pulse|Introduzca|Elija|Toque|"
                   r"Verifique|Revise|Espere|Abra|Vuelva|Pruebe|Use|Mire|Ponga|Diga|Confirme|Intente|Cr[ée]a(?:le|lo)|Créele)\b", re.I)
# Said on purpose. A key here needs its reason beside it.
ALLOWED = {
    # (key, word)
}


def wrong(text):
    bad = [m.group(0).strip() for m in VOS.finditer(text)] + [m.group(0).strip() for m in USTED.finditer(text)]
    for m in ENDING.finditer(text):
        w = m.group(0).lower()
        if w in VOS_RAS or (w not in FINE and not FUTURE.search(w)):
            bad.append(m.group(0))
    return bad


print("\nthe check knows vos and usted when it sees them")
for text in ("¿Querés que lo apague?", "Tocá para abrir", "Escribile a la familia", "Volvé a entrar", "Si comprás algo",
             "Conectate al wifi", "Haga clic aquí", "Llame a usted mismo", "Vos", "¿Tenéis hambre?", "Dale, ya va"):
    check(text, wrong(text))
for text in ("¿Quieres que lo apague?", "Toca para abrir", "Mañana podrás verlo y además será más fácil", "Ya lo guardé y lo escribí",
             "Está después del jardín inglés", "Que alguien lo abra", "Ustedes ya comieron", "Cuando quieras, dímelo", "Creé la carpeta"):
    check(text, not wrong(text), wrong(text))

if I18N:
    with open(os.path.join(I18N, "es.json"), encoding="utf-8") as f:
        es = json.load(f)
    print("\nes.json speaks of \"tú\"")
    bad = {k: w for k, v in es.items() if isinstance(v, str)
           for w in [[x for x in wrong(v) if (k, x.lower()) not in ALLOWED]] if w}
    check(f"{len(es)} texts", not bad, bad)

app = os.path.join(HERE, "..", "..", "proxy", "android", "app", "src", "main", "res")
if os.path.isdir(app):
    print("\nand so does the app, with every text in both languages")
    texts = {}
    for d in ("values", "values-es"):
        with open(os.path.join(app, d, "strings.xml"), encoding="utf-8") as f:
            texts[d] = dict(re.findall(r'<string name="(\w+)">(.*?)</string>', f.read(), re.S))
    check("the same keys", texts["values"].keys() == texts["values-es"].keys(),
          texts["values"].keys() ^ texts["values-es"].keys())
    marks = {k: (v, texts["values-es"].get(k, "")) for k, v in texts["values"].items()
             if sorted(re.findall(r"%\d\$[sd]", v)) != sorted(re.findall(r"%\d\$[sd]", texts["values-es"].get(k, "")))}
    check("the same blanks to fill", not marks, marks)
    bad = {k: wrong(v) for k, v in texts["values-es"].items() if wrong(v)}
    check("tú", not bad, bad)

print()
if failures:
    print(f"{len(failures)} FAILED: {failures}")
    raise SystemExit(1)
print("all checks passed")
