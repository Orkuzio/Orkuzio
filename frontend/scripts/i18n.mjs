// Controlla le traduzioni dell'interfaccia (`npm run check`):
// - ogni tr("…") ha la sua voce in src/i18n/en.json, con gli stessi segnaposto {0}, {1}…;
// - nessuna voce è rimasta senza uso;
// - nessun testo italiano nel JSX è fuori da tr().
import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";

import ts from "typescript";

const root = join(import.meta.dirname, "..", "src");
const dictionary = JSON.parse(readFileSync(join(root, "i18n/en.json"), "utf8"));
const server = JSON.parse(readFileSync(join(root, "i18n/server.en.json"), "utf8"));
const problems = [];
const used = new Set();
const SHOWN = new Set(["title", "aria-label", "placeholder", "alt", "label", "description"]);
const ITALIAN =
  /[àèéìòù]|\b(il|lo|gli|un|una|di|del|della|dei|delle|che|non|per|con|dal|dalla|nel|nella|sul|sono|senza|nessun[ao]?|modell[oi]|agenti|salva|annulla|elimina|aggiungi|chiudi|apri|cerca|tutt[ie]|modifica|riprova|lavor[oi])\b/i;
const CALLS = new Set(["tr", "pageTitle"]);

const holes = (text) => (text.match(/\{\d+\}/g) ?? []).sort().join();

function check(file) {
  const source = ts.createSourceFile(file, readFileSync(file, "utf8"), ts.ScriptTarget.Latest, true);
  const report = (node, message) =>
    problems.push(`${relative(join(root, ".."), file)}:${source.getLineAndCharacterOfPosition(node.getStart()).line + 1} ${message}`);
  const visit = (node) => {
    if (ts.isStringLiteralLike(node)) used.add(node.text);
    if (ts.isCallExpression(node) && CALLS.has(node.expression.getText()) && node.arguments[0] && ts.isStringLiteralLike(node.arguments[0])) {
      const text = node.arguments[0].text;
      if (!Object.hasOwn(dictionary, text)) report(node, `manca la traduzione: ${JSON.stringify(text)}`);
    }
    if (ts.isJsxText(node) && ITALIAN.test(node.text)) report(node, `testo fuori da tr(): ${node.text.trim().slice(0, 80)}`);
    if (ts.isJsxAttribute(node) && SHOWN.has(node.name.getText()) && node.initializer && ts.isStringLiteral(node.initializer) && ITALIAN.test(node.initializer.text))
      report(node, `testo fuori da tr(): ${node.initializer.text.slice(0, 80)}`);
    ts.forEachChild(node, visit);
  };
  visit(source);
}

(function walk(folder) {
  for (const entry of readdirSync(folder, { withFileTypes: true })) {
    const path = join(folder, entry.name);
    if (entry.isDirectory()) walk(path);
    else if (/\.tsx?$/.test(entry.name)) check(path);
  }
})(root);

for (const [text, translated] of [...Object.entries(dictionary), ...Object.entries(server)])
  if (holes(text) !== holes(translated)) problems.push(`segnaposto diversi: ${JSON.stringify(text)}`);
for (const text of Object.keys(dictionary)) if (!used.has(text)) problems.push(`voce senza uso in en.json: ${JSON.stringify(text)}`);

if (problems.length) {
  console.error(problems.join("\n") + `\n${problems.length} problemi di traduzione`);
  process.exit(1);
}
console.log(`traduzioni: ${Object.keys(dictionary).length} testi, ${Object.keys(server).length} messaggi del server`);
