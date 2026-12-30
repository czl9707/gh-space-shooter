// Lists the bundled Python functions that no render uses, largest first.
// Usage: node audit.mjs <runtime-dir>, on a runtime built with AUDIT=1.
// Each is a candidate for cuts.txt, once reading it shows that it cannot run.
import { readFile } from "node:fs/promises";
import { join, resolve } from "node:path";
import { startFrom } from "./node.js";
import { sampleData } from "../test/sample.js";

const directory = resolve(process.argv[2]);
const app = await readFile(join(directory, "app.bin"));
const { module, render } = await startFrom(directory);
const run = (code) => {
  const size = module.ccall("run_source", "number", ["string"], [`output = ""\n${code}`]);
  if (size < 0) throw new Error("The Python code failed");
  const start = module.ccall("result_data", "number", [], []);
  return new TextDecoder().decode(module.HEAPU8.slice(start, start + size));
};

// The names in app.bin; main.c describes its layout.
const names = [];
for (let position = 4; position < app.length; ) {
  const end = app.indexOf(0, position);
  names.push(app.toString("utf8", position, end));
  position = end + 5 + Math.abs(app.readInt32LE(end + 1));
}

run(`
import sys
seen = set()
sys.setprofile(lambda frame, event, arg: seen.add(frame.f_code) if event == "call" else None)
# Load everything again, to see what loading uses.
names = [name for name in ${JSON.stringify(names)} if name != "_frozen_importlib"]
for name in names:
    sys.modules.pop(name, None)
import web_render
`);
for (const format of ["svg", "gif", "webp"]) {
  for (const strategy of ["column", "row", "random"]) {
    for (const data of [sampleData(2), sampleData(1, 0), sampleData(1, 1)]) {
      render({ data, strategy, format, seed: 1 });
    }
  }
}
console.log(
  run(`
sys.setprofile(None)
import marshal, _imp
used = {(code.co_filename, code.co_qualname, code.co_firstlineno) for code in seen}
rows = []
def visit(code, module):
    for item in code.co_consts:
        if hasattr(item, "co_consts"):
            is_function = item.co_flags & 2
            if is_function and (module, item.co_qualname, item.co_firstlineno) not in used:
                rows.append((len(marshal.dumps(item)), module, item.co_qualname))
            else:
                visit(item, module)
for name in names:
    code = _imp.get_frozen_object(name)
    if name in sys.modules:
        visit(code, name)
    else:
        rows.append((len(marshal.dumps(code)), name, "(never imported)"))
rows.sort(reverse=True)
lines = [f"{sum(row[0] for row in rows)} bytes in {len(rows)} unused functions"]
lines += [f"{size:7} {module}: {name}" for size, module, name in rows]
output = "\\n".join(lines)
`),
);
