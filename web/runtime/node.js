// Starts a built runtime under Node, for the build and the tests.
import { readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { startPython } from "../src/python.js";

/** Counts how often the file with rare code was loaded. */
export const loaded = { rare: 0 };

export async function startFrom(directory, wasm = "runtime.wasm") {
  const file = (name) => join(resolve(directory), name);
  const { default: createModule } = await import(pathToFileURL(file("runtime.mjs")));
  return startPython(createModule, readFileSync(file("app.bin")), {
    instantiate: async (imports) =>
      new WebAssembly.Instance(new WebAssembly.Module(readFileSync(file(wasm))), imports),
    compileRare() {
      loaded.rare += 1;
      return new WebAssembly.Module(readFileSync(file("rare.wasm")));
    },
  });
}
