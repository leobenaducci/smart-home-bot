"""The chat draws ✅/❌ under a reply that ends in a plain yes/no question.

`yesNoTail` in templates/chat.html decides which replies get the card when
Alfred asked in prose instead of writing a :::yes-no block. This runs that
function, as the page ships it, under node: a card on a question that cannot be
answered by tapping is worse than no card, so both halves are pinned.

    python test_yes_no_tail.py
"""
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

YES = [
    '¿Querés que le avise a Mora que llegás tarde?',
    'Listo, quedó anotado. ¿Quieres que te recuerde el jueves por la tarde lo de Tomi?',
    'Tengo el borrador listo. ¿Lo envío?',
    'La luz «Oficina Tomi» choca con la cámara. **¿Renombro esa luz?**',
    '💬 Juana: ¿Te recuerdo mañana a las 9 pasar a buscar a Pili?',
    '¿Ibas a la clase de hoy?',
    'Shall I add milk to the list?',
    'Done. Do you want me to tell Nico?',
]
NO = [
    '¿A qué hora querés que te lo recuerde?',
    '¿Te recuerdo hoy o el lunes?',
    '¿La envío, o preferís que no responda?',
    '¿Cómo las llamamos?',
    '¿Me indica el día y la hora de la cita?',
    'Which one, the 11 or the 12?',
    'Quedó anotado para el jueves.',
    '¿Querés que lo agregue? Avisame y lo hago.',   # does not end on the question
]


def main():
    node = shutil.which('node')
    if not node:
        print('SKIP    node is not installed')
        return 0
    src = open(os.path.join(HERE, 'templates', 'chat.html'), encoding='utf-8').read()
    start = src.index('  var YN_OPENERS')
    end = src.index('  function parseAskBlock')
    script = (src[start:end] + '\nvar cases = ' + json.dumps({'yes': YES, 'no': NO}) + ';\n'
              'console.log(JSON.stringify({yes: cases.yes.map(yesNoTail), no: cases.no.map(yesNoTail)}));\n')
    out = subprocess.run([node, '-e', script], capture_output=True, text=True, check=True).stdout
    got = json.loads(out)
    failed = 0
    for text, card in zip(YES, got['yes']):
        ok = card is True
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'}    card:    {text}")
    for text, card in zip(NO, got['no']):
        ok = card is False
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'}    no card: {text}")
    print('\nall checks passed' if not failed else f'\n{failed} failed')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
