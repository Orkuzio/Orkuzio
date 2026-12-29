"use strict";
// Le novità di una versione, prese da CHANGELOG.md: `node notes.js 0.4.0`.

const fs = require("node:fs");
const path = require("node:path");

function notes(changelog, version) {
  const lines = changelog.split(/\r?\n/);
  const start = lines.findIndex((line) => line.startsWith("## ") && line.slice(3).split(" ")[0] === version);
  if (start < 0) return "";
  const length = lines.slice(start + 1).findIndex((line) => line.startsWith("## "));
  return lines.slice(start + 1, length < 0 ? undefined : start + 1 + length).join("\n").trim();
}

if (require.main === module) {
  const version = process.argv[2];
  const text = notes(fs.readFileSync(path.join(__dirname, "..", "..", "CHANGELOG.md"), "utf8"), version);
  if (!text) {
    console.error(`CHANGELOG.md non ha le novità della versione ${version}`);
    process.exit(1);
  }
  console.log(text);
}

module.exports = { notes };
