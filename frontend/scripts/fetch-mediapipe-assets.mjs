// Prepares the in-browser presentation analyser assets under public/mediapipe/ so the site
// serves them itself (no third-party requests at runtime):
//   - the MediaPipe Tasks Vision WASM runtime, copied from node_modules/@mediapipe/tasks-vision
//   - the face landmarker and pose landmarker (lite) models, downloaded once from Google's
//     model bucket and verified against pinned SHA-256 hashes.
// Files that already exist with the right hash are left alone. Set MEDIAPIPE_SKIP_ASSETS=1 to
// skip this step (the app then reports presentation analysis as unavailable).
import { createHash } from "node:crypto";
import { copyFile, mkdir, readFile, rename, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const outDir = join(root, "public", "mediapipe");
const wasmSrc = join(root, "node_modules", "@mediapipe", "tasks-vision", "wasm");

const MODELS = [
  {
    file: "face_landmarker.task",
    url: "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task",
    sha256: "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff",
  },
  {
    file: "pose_landmarker_lite.task",
    url: "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task",
    sha256: "59929e1d1ee95287735ddd833b19cf4ac46d29bc7afddbbf6753c459690d574a",
  },
];
const WASM_FILES = ["vision_wasm_internal.js", "vision_wasm_internal.wasm"];

const sha256 = (buf) => createHash("sha256").update(buf).digest("hex");

async function existingHash(path) {
  try {
    return sha256(await readFile(path));
  } catch {
    return null;
  }
}

async function main() {
  if (process.env.MEDIAPIPE_SKIP_ASSETS === "1") {
    console.log("[mediapipe] MEDIAPIPE_SKIP_ASSETS=1: skipping presentation analyser assets");
    return;
  }
  await mkdir(join(outDir, "wasm"), { recursive: true });
  await mkdir(join(outDir, "models"), { recursive: true });

  for (const name of WASM_FILES) {
    await copyFile(join(wasmSrc, name), join(outDir, "wasm", name));
  }

  for (const model of MODELS) {
    const target = join(outDir, "models", model.file);
    if ((await existingHash(target)) === model.sha256) continue;
    console.log(`[mediapipe] downloading ${model.file}`);
    const res = await fetch(model.url);
    if (!res.ok) throw new Error(`${model.file}: HTTP ${res.status}`);
    const buf = Buffer.from(await res.arrayBuffer());
    const got = sha256(buf);
    if (got !== model.sha256) {
      throw new Error(`${model.file}: SHA-256 mismatch (expected ${model.sha256}, got ${got})`);
    }
    await writeFile(`${target}.part`, buf);
    await rename(`${target}.part`, target);
  }
  console.log("[mediapipe] presentation analyser assets ready in public/mediapipe/");
}

main().catch((err) => {
  console.error(`[mediapipe] ${err.message}`);
  console.error("[mediapipe] Set MEDIAPIPE_SKIP_ASSETS=1 to build without presentation analysis.");
  process.exit(1);
});
