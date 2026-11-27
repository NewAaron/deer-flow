import { execFileSync } from "node:child_process";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { basename, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import ts from "typescript";

const revision = "5bb1bae7e1cb8346ce217c6c800876437234fab3";
const modules = ["amap-loader", "coordinates", "amap-view"];
const output = fileURLToPath(new URL("../vendor/cvci-map/", import.meta.url));
const [repository, mode] = process.argv.slice(2);
if (!repository || (mode !== undefined && mode !== "--check")) {
  throw new Error(
    "Usage: node scripts/sync-cvci-map.mjs <CVCI checkout> [--check]",
  );
}

const sources = new Map(
  modules.map((name) => [
    resolve(output, `${name}.ts`),
    execFileSync(
      "git",
      ["-C", repository, "show", `${revision}:cvci-map/src/${name}.ts`],
      {
        encoding: "utf8",
      },
    ),
  ]),
);
const options = {
  target: ts.ScriptTarget.ES2022,
  module: ts.ModuleKind.ES2022,
  strict: true,
  skipLibCheck: true,
  declaration: true,
  noEmitOnError: true,
  newLine: ts.NewLineKind.LineFeed,
};
const host = ts.createCompilerHost(options);
const getSourceFile = host.getSourceFile.bind(host);
host.getSourceFile = (
  name,
  languageVersion,
  onError,
  shouldCreateNewSourceFile,
) => {
  const source = sources.get(resolve(name));
  return source === undefined
    ? getSourceFile(name, languageVersion, onError, shouldCreateNewSourceFile)
    : ts.createSourceFile(name, source, languageVersion);
};

const program = ts.createProgram([...sources.keys()], options, host);
const files = new Map();
const result = program.emit(undefined, (path, content) => {
  files.set(
    basename(path),
    `// Generated from CVCI ${revision}. See README.md.\n${content}`,
  );
});
if (result.emitSkipped || files.size !== modules.length * 2) {
  throw new Error(
    result.diagnostics
      .map(({ messageText }) =>
        ts.flattenDiagnosticMessageText(messageText, "\n"),
      )
      .join("\n"),
  );
}
if (mode !== "--check") mkdirSync(output, { recursive: true });
for (const [name, content] of files) {
  const target = resolve(output, name);
  if (mode === "--check") {
    if (readFileSync(target, "utf8").replaceAll("\r\n", "\n") !== content) {
      throw new Error(`${name} differs from CVCI ${revision}`);
    }
  } else {
    writeFileSync(target, content, "utf8");
  }
}
