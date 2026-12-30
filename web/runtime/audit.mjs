// Lists the bundled Python functions that no render uses, largest first.
// Usage: node audit.mjs <runtime-dir>
// Each is a candidate for cuts.txt, once reading it shows that it cannot run.
import { readFile } from "node:fs/promises";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { startPython } from "../src/python.js";
import { sampleData } from "../test/sample.js";

const directory = resolve(process.argv[2]);
const { default: createModule } = await import(pathToFileURL(join(directory, "runtime.mjs")));
const python = await startPython(createModule, await readFile(join(directory, "app.zip")));
const run = (code) => {
  if (python.module.ccall("PyRun_SimpleString", "number", ["string"], [code])) process.exit(1);
};

run(`
import sys
seen = set()
sys.setprofile(lambda frame, event, arg: event == "call" and seen.add(frame.f_code))
# Load everything again, to see what loading uses.
for name, module in list(sys.modules.items()):
    if getattr(module, "__file__", "") and "/app.zip" in module.__file__ and name[:4] != "enco":
        del sys.modules[name]
import web_render
`);
for (const format of ["svg", "gif", "webp"]) {
  for (const strategy of ["column", "row", "random"]) {
    for (const data of [sampleData(2), sampleData(1, 0), sampleData(1, 1)]) {
      python.render({ data, strategy, format, seed: 1 });
    }
  }
}
run(`
sys.setprofile(None)
import marshal
from zipimport import zipimporter
archive = zipimporter("/app.zip")
used = {(code.co_filename, code.co_qualname, code.co_firstlineno) for code in seen}
rows = []
def visit(code, module):
    for item in code.co_consts:
        if hasattr(item, "co_consts"):
            key = (module, item.co_qualname, item.co_firstlineno)
            is_function = item.co_flags & 2
            if is_function and key not in used:
                rows.append((len(marshal.dumps(item)), module, item.co_qualname))
            else:
                visit(item, module)
for path in archive._get_files():
    if path.endswith(".pyc"):
        module = path[:-4].replace("/", ".").removesuffix(".__init__")
        if module in sys.modules:
            visit(marshal.loads(archive.get_data(path)[16:]), module)
        else:
            rows.append((len(archive.get_data(path)), module, "(never imported)"))
rows.sort(reverse=True)
print(sum(row[0] for row in rows), "bytes in", len(rows), "unused functions")
for size, module, name in rows:
    print(f"{size:7} {module}: {name}")
`);
