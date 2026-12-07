import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const mobileRoot = path.resolve(__dirname, "..");
const repoRoot = path.resolve(mobileRoot, "..");
const wwwDir = path.join(mobileRoot, "www");
const bridgeSrc = path.join(mobileRoot, "www_src", "mobile_bridge.js");

fs.mkdirSync(wwwDir, { recursive: true });

let html = fs.readFileSync(path.join(repoRoot, "web_ui.html"), "utf8");
const bridgeTag = '  <script src="/mobile_bridge.js"></script>\n';
if (!html.includes('src="/mobile_bridge.js"')) {
  if (!html.includes("<title>Circle Studio</title>")) {
    throw new Error("Could not find <title>Circle Studio</title> marker in web_ui.html");
  }
  html = html.replace(
    "  <title>Circle Studio</title>\n",
    `  <title>Circle Studio</title>\n${bridgeTag}`
  );
}

fs.writeFileSync(path.join(wwwDir, "index.html"), html, "utf8");
fs.copyFileSync(bridgeSrc, path.join(wwwDir, "mobile_bridge.js"));
fs.copyFileSync(path.join(repoRoot, "New_Logo.png"), path.join(wwwDir, "New_Logo.png"));
fs.copyFileSync(path.join(repoRoot, "logo.svg"), path.join(wwwDir, "logo.svg"));

console.log("Prepared Capacitor www bundle at:", wwwDir);
