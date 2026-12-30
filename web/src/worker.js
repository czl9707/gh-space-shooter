import { startPython } from "./python.js?v=__VERSION__";
import createModule from "./runtime.mjs?v=__VERSION__";

/** Fetch a file that the build compressed, since not every host does that itself. */
async function fetchCompressed(name, type) {
  const response = await fetch(`${name}.gz?v=__VERSION__`);
  if (!response.ok) throw new Error(`Could not load ${name} (${response.status})`);
  const body = response.body.pipeThrough(new DecompressionStream("gzip"));
  return new Response(body, { headers: { "Content-Type": type } });
}

async function start() {
  // Compiles while it downloads, next to fetching the Python code.
  const wasm = fetchCompressed("runtime.wasm", "application/wasm");
  const app = fetchCompressed("app.bin", "application/octet-stream").then((r) => r.arrayBuffer());
  return startPython(createModule, new Uint8Array(await app), {
    instantiate: async (imports) =>
      (await WebAssembly.instantiateStreaming(wasm, imports)).instance,
    compileRare() {
      // Python cannot pause here, so this request must finish before going on.
      const request = new XMLHttpRequest();
      request.open("GET", "rare.wasm?v=__VERSION__", false);
      request.responseType = "arraybuffer";
      request.send();
      if (request.status !== 200) throw new Error(`Could not load rare.wasm (${request.status})`);
      return new WebAssembly.Module(request.response);
    },
  });
}

const python = start();
python.then(
  () => postMessage({ type: "ready" }),
  (error) => postMessage({ type: "failed", message: error.message }),
);

onmessage = async ({ data: request }) => {
  try {
    const bytes = (await python).render(request);
    postMessage({ type: "rendered", bytes }, [bytes.buffer]);
  } catch (error) {
    console.error(error.details ?? error);
    postMessage({ type: "error", message: `Could not make the animation: ${error.message}` });
  }
};
