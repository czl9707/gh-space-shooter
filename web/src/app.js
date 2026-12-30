// The build fills in the address of the contribution service.
const CONTRIBUTIONS_API_URL = "__CONTRIBUTIONS_API_URL__";
const MEDIA_TYPES = { gif: "image/gif", webp: "image/webp", svg: "image/svg+xml" };

const main = document.querySelector("main");
const usernameInput = document.getElementById("username");
const image = document.getElementById("gifImage");
const errorBox = document.getElementById("error");
const progress = document.getElementById("progress");
const downloadLink = document.getElementById("gifImageDownload");

let current = null; // { file, url } of the animation on screen
let renderer = startRenderer(); // Starts loading before the visitor needs it.

/** Run the renderer in a worker, so the page stays responsive. */
function startRenderer() {
  const worker = new Worker("worker.js", { type: "module" });
  let pending = null;
  const ready = new Promise((resolve, reject) => {
    worker.onmessage = ({ data }) => {
      if (data.type === "ready") resolve();
      else if (data.type === "failed") reject(new Error(data.message));
      else if (data.type === "rendered") pending.resolve(data.bytes);
      else pending.reject(new Error(data.message));
    };
    worker.onerror = (event) => {
      const error = new Error(event.message || "The renderer could not be loaded");
      reject(error);
      pending?.reject(error);
    };
  });
  ready.catch(() => {}); // Reported when the visitor asks for an animation.
  return {
    ready,
    render: (request) =>
      new Promise((resolve, reject) => {
        pending = { resolve, reject };
        worker.postMessage(request);
      }),
    stop: () => worker.terminate(),
  };
}

async function fetchContributions(username) {
  let response;
  try {
    const query = new URLSearchParams({ username: username.toLowerCase() });
    response = await fetch(`${CONTRIBUTIONS_API_URL}/contributions?${query}`);
  } catch {
    throw new Error("The contribution service could not be reached. Try again later.");
  }
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.error ?? "Could not load the contributions");
  return body;
}

async function generate() {
  const username = usernameInput.value.trim();
  if (!username || main.dataset.state === "generating") return;
  const strategy = document.getElementById("strategy").value;
  const format = document.getElementById("format").value;

  main.dataset.state = "generating";
  progress.textContent = "Loading contributions...";
  try {
    const data = await fetchContributions(username);
    progress.textContent = "Starting the renderer. The first visit takes a little longer...";
    try {
      await renderer.ready;
    } catch {
      renderer.stop();
      renderer = startRenderer(); // One more try, in case the connection dropped.
      await renderer.ready;
    }
    progress.textContent = "Generating your animation...";
    const bytes = await renderer.render({ data, strategy, format });

    const name = `${username}-space-shooter.${format}`;
    const file = new File([bytes], name, { type: MEDIA_TYPES[format] });
    if (current) URL.revokeObjectURL(current.url);
    current = { file, url: URL.createObjectURL(file) };
    image.src = current.url;
    downloadLink.href = current.url;
    downloadLink.download = name;
    main.dataset.state = "success";
  } catch (error) {
    errorBox.textContent = error.message;
    main.dataset.state = "error";
  }
}

async function share() {
  const content = {
    title: "GitHub Space Shooter",
    text: "Check out my GitHub contribution graph as a space shooter!",
    files: current ? [current.file] : [],
  };
  if (!current || !navigator.canShare?.(content)) return;
  try {
    await navigator.share(content);
  } catch (error) {
    if (error.name !== "AbortError") throw error; // The visitor closed the dialog.
  }
}

document.getElementById("submitBtn").addEventListener("click", generate);
document.getElementById("shareBtn").addEventListener("click", share);
