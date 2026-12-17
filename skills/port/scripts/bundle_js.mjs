import {mkdir, readdir, readFile, writeFile} from "node:fs/promises";
import {basename, join} from "node:path";

const [, , modulesDir, entriesDir, distDir] = process.argv;
if (!distDir) throw new Error("usage: node bundle_js.mjs <modules dir> <entries dir> <dist dir>");

const scripts = async dir => (await readdir(dir)).filter(name => name.endsWith(".js")).sort();
const start = /\n(?=(?:async function|function|class|const|let)\b)/;

function declared(chunk) {
    const named = /^(?:async function\*?|function\*?|class|const|let)\s+([\w$]+)/.exec(chunk);
    if (named) return [named[1]];
    const group = /^(?:const|let)\s+[{[]([^}\]]+)[}\]]/.exec(chunk)?.[1] ?? "";
    return group.split(",").map(part => part.split(":").at(-1).split("=")[0].replace("...", "").trim()).filter(Boolean);
}

const owner = new Map();
for (const file of await scripts(modulesDir)) {
    const text = (await readFile(join(modulesDir, file), "utf8")).trim();
    const wrong = /^(?:export|import|var)\b.*|^(?:const|let)\s+[\w$]+\s*=[^([{`'"\n]*,\s*[\w$]+\s*=.*/m.exec(text);
    if (wrong) throw new Error(`${file}: в модулях нельзя export, import, var и несколько имён в одном const: ${wrong[0].slice(0, 80)}`);
    for (const chunk of text.split(start).map(part => part.trimEnd()).filter(Boolean)) {
        const names = declared(chunk);
        if (!names.length) throw new Error(`${file}: на верхнем уровне допустимы только function, class, const, let: ${chunk.slice(0, 80)}`);
        for (const name of names) {
            if (owner.has(name)) throw new Error(`${file}: имя ${name} уже объявлено в ${owner.get(name).file}`);
            owner.set(name, {chunk, file});
        }
    }
}

function needed(entry) {
    const taken = new Set();
    const ordered = [];
    const visit = text => {
        for (const name of new Set(text.match(/[\p{L}_$][\p{L}\p{N}_$]*/gu))) {
            const chunk = owner.get(name)?.chunk;
            if (!chunk || taken.has(chunk)) continue;
            taken.add(chunk);
            visit(chunk);
            ordered.push(chunk);
        }
    };
    visit(entry);
    return ordered;
}

await mkdir(distDir, {recursive: true});
let total = 0;
for (const file of await scripts(entriesDir)) {
    const entry = (await readFile(join(entriesDir, file), "utf8")).trim();
    const code = `${[...needed(entry), entry].join("\n\n")}\n`;
    new Function("context", "value", "exit", `"use strict";\n${code}`);
    await writeFile(join(distDir, file), code);
    const bytes = Buffer.byteLength(code);
    total += bytes;
    const exits = [...new Set([...entry.matchAll(/\bexit\.([\w$]+)\(/g)].map(match => match[1]))];
    console.log(JSON.stringify({script: basename(file, ".js"), bytes, exits}));
}
console.log(JSON.stringify({total_bytes: total}));
