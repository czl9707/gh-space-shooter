// Starts the Python runtime and passes requests to it. Used by the page's
// worker, and by the build and tests under Node.

/**
 * @param createModule the default export of runtime.mjs
 * @param app bytes of app.bin, the Python code
 * @param files `instantiate(imports)` starts runtime.wasm and resolves to its
 *   instance. `compileRare()` returns the module of rare.wasm without waiting.
 */
export async function startPython(createModule, app, { instantiate, compileRare }) {
  const errors = [];
  let stopped;
  const failed = new Promise((_, reject) => (stopped = reject));
  let link;
  const starting = createModule({
    printErr: (line) => errors.push(line),
    instantiateWasm(imports, done) {
      link = linkRareCode(imports, compileRare);
      instantiate(link.imports).then((instance) => {
        link.instance = instance;
        done(instance);
      }, stopped);
      return {};
    },
  });
  const module = await Promise.race([failed, starting]);

  const failure = () => {
    // The last line names the error, after the functions it passed through.
    const error = new Error(errors.at(-1) ?? "The renderer stopped unexpectedly");
    error.details = errors.splice(0).join("\n");
    return error;
  };

  // Python reads its code from here for as long as it runs.
  const address = module.ccall("malloc", "number", ["number"], [app.length]);
  module.HEAPU8.set(app, address);
  if (module.ccall("start_python", "number", ["number"], [address]) !== 0) throw failure();

  return {
    module,
    instance: link.instance,
    /** Render `{data, strategy, format}` and return the encoded bytes. */
    render(request) {
      const size = module.ccall(
        "render_request",
        "number",
        ["string"],
        [JSON.stringify(request)],
      );
      if (size < 0) throw failure();
      const start = module.ccall("result_data", "number", [], []);
      const bytes = module.HEAPU8.slice(start, start + size);
      module.ccall("release_result", null, [], []);
      return bytes;
    },
  };
}

/**
 * runtime.wasm has only the functions that run in normal use. The others, such
 * as error handling, are in rare.wasm. Until it is needed, stand-ins take their
 * places in a function table. The first call to one loads the file, which
 * replaces all of them.
 */
function linkRareCode(imports, compileRare) {
  const link = { instance: null };
  const standIns = new Proxy(
    {},
    {
      get:
        (_, index) =>
        (...args) => {
          const primary = link.instance.exports;
          // The build shortens the table's name, so look for the one that changes.
          const places = Object.values(primary)
            .filter((item) => item instanceof WebAssembly.Table && index < item.length)
            .map((table) => ({ table, standIn: table.get(Number(index)) }));
          new WebAssembly.Instance(compileRare(), { primary });
          const place = places.find((p) => p.table.get(Number(index)) !== p.standIn);
          return place.table.get(Number(index))(...args);
        },
    },
  );
  link.imports = new Proxy(imports, {
    get: (all, name) => (name.startsWith("placeholder") ? standIns : all[name]),
  });
  return link;
}
