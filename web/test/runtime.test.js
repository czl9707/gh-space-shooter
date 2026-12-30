// Tests the built runtime. Set RUNTIME_DIR to the output of runtime/build.sh.
// Set REFERENCE_PYTHON to a Python with this package's dependencies to also
// compare each format with the command line tool's output.
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { mkdtemp, readFile, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { before, test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { promisify } from "node:util";

import { startPython } from "../src/python.js";
import { sampleData } from "./sample.js";

const runtimeDir = path.resolve(process.env.RUNTIME_DIR ?? "build/runtime");
const reference = process.env.REFERENCE_PYTHON;
const compare = fileURLToPath(new URL("compare.py", import.meta.url));

let python;
before(async () => {
  const { default: createModule } = await import(
    pathToFileURL(path.join(runtimeDir, "runtime.mjs"))
  );
  python = await startPython(createModule, await readFile(path.join(runtimeDir, "app.zip")));
});

const text = (bytes, start, end) => new TextDecoder("latin1").decode(bytes.slice(start, end));

for (const [format, strategy, matches] of [
  ["gif", "random", (b) => text(b, 0, 6) === "GIF89a"],
  ["webp", "column", (b) => text(b, 0, 4) === "RIFF" && text(b, 8, 12) === "WEBP"],
  ["svg", "row", (b) => /^<(!DOCTYPE )?svg/.test(text(b, 0, 20))],
  ["svg", "random", (b) => /^<(!DOCTYPE )?svg/.test(text(b, 0, 20))],
  ["svg", "column", (b) => /^<(!DOCTYPE )?svg/.test(text(b, 0, 20))],
]) {
  test(`renders ${format} with the ${strategy} strategy like the command line tool`, async (t) => {
    const request = { data: sampleData(), strategy, format, seed: 1 };
    const bytes = python.render(request);
    assert.ok(matches(bytes));
    if (!reference) return t.diagnostic("REFERENCE_PYTHON is not set, so nothing was compared");

    const folder = await mkdtemp(path.join(tmpdir(), "web-render-"));
    const [requestFile, output] = ["request.json", "output"].map((n) => path.join(folder, n));
    await writeFile(requestFile, JSON.stringify(request));
    await writeFile(output, bytes);
    const { stdout } = await promisify(execFile)(reference, [compare, requestFile, output]);
    t.diagnostic(stdout.trim());
  });
}

test("renders a graph without contributions", () => {
  for (const format of ["gif", "webp", "svg"]) {
    const bytes = python.render({ data: sampleData(52, 0), strategy: "random", format });
    assert.ok(bytes.length > 0, format);
  }
});

test("reports an error and keeps working afterwards", () => {
  assert.throws(
    () => python.render({ data: sampleData(4), strategy: "nope", format: "svg" }),
    /KeyError.*nope/,
  );
  assert.ok(python.render({ data: sampleData(4), strategy: "row", format: "svg" }).length > 0);
});
