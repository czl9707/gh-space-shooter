// Starts the Python runtime and passes requests to it. Used by the page's
// worker, and by the build and tests under Node.

/**
 * @param createModule the default export of runtime.mjs
 * @param appZip bytes of the Python code archive
 * @param options extra settings for the module, such as instantiateWasm
 */
export async function startPython(createModule, appZip, options = {}) {
  const errors = [];
  const module = await createModule({
    printErr: (line) => errors.push(line.replace(/\x1b\[[\d;]*m/g, "")), // Drop colours.
    ...options,
  });

  const failure = () => {
    // The last line of a Python traceback names the error.
    const error = new Error(errors.at(-1) ?? "The renderer stopped unexpectedly");
    error.details = errors.splice(0).join("\n");
    return error;
  };

  module.FS.writeFile("/app.zip", appZip);
  if (module.ccall("start_python", "number", [], []) !== 0) throw failure();

  return {
    module,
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
