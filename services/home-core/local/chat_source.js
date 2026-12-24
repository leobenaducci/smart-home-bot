// The chat page as a browser gets its words: every `t('key')` in the template
// replaced by the English text of the catalogue, the way Jinja would. The node
// tests cut functions out of templates/chat.html and run them; since the page's
// texts come from i18n/, a raw function is not JavaScript any more.
const fs = require('fs');
const path = require('path');

function catalogue() {
  for (const p of [path.join(__dirname, 'i18n', 'en.json'),
                   path.join(__dirname, '..', '..', '..', 'i18n', 'en.json')]) {
    if (fs.existsSync(p)) return JSON.parse(fs.readFileSync(p, 'utf8'));
  }
  throw new Error('no i18n/en.json beside the portal or at the root of the repository');
}

const EN = catalogue();

exports.EN = EN;
exports.html = function () {
  const raw = fs.readFileSync(path.join(__dirname, 'templates', 'chat.html'), 'utf8');
  return raw.replace(/\{\{\s*t\('([^']+)'\)\s*\|\s*tojson\s*\}\}/g, (whole, key) => {
    if (!(key in EN)) throw new Error(`chat.html asks for ${key}, which en.json does not have`);
    return JSON.stringify(EN[key]);
  });
};
