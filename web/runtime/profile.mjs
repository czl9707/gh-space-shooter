// Records which functions a runtime uses, so build.sh can move the rest out.
// Usage: node profile.mjs <runtime-dir> <wasm-file> <output-file> <format> <graphs>
// The wasm file, in the runtime directory, is instrumented by wasm-split.
import { writeFile } from "node:fs/promises";
import { startFrom } from "./node.js";
import { sampleGraphs } from "../test/sample.js";

const [directory, wasm, output, format, count] = process.argv.slice(2);
const strategies = ["column", "row", "random"];
const { module, render, instance } = await startFrom(directory, wasm);
let seed = 0;
for (const data of sampleGraphs(Number(count))) {
  render({ data, strategy: strategies[seed % 3], format, seed });
  seed += 1;
}
const size = instance.exports.__write_profile(0, 0);
const start = module.ccall("malloc", "number", ["number"], [size]);
instance.exports.__write_profile(start, size);
await writeFile(output, module.HEAPU8.slice(start, start + size));
