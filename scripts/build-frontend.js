const fs = require("node:fs");
const path = require("node:path");
const { buildSync } = require("../frontend/node_modules/esbuild");

const root = path.join(__dirname, "..");
const dist = path.join(root, "dist");
const dependencies = path.join(root, "frontend", "node_modules");
const indexPath = path.join(root, "index.html");
const assetsPath = path.join(root, "assets");
const clientId = process.env.GOOGLE_CLIENT_ID;

if (clientId && !/^[a-z0-9_-]+\.apps\.googleusercontent\.com$/i.test(clientId)) {
    throw new Error("GOOGLE_CLIENT_ID must be a Google OAuth client ID");
}

if (!fs.lstatSync(indexPath).isFile() || !fs.lstatSync(assetsPath).isDirectory()) {
    throw new Error("Expected a regular index.html file and an assets directory");
}

const html = fs.readFileSync(indexPath, "utf8");
const builtHtml = clientId
    ? html.replace('data-google-client-id=""', `data-google-client-id="${clientId}"`)
    : html;

fs.rmSync(dist, { recursive: true, force: true });
fs.mkdirSync(dist);
fs.cpSync(assetsPath, path.join(dist, "assets"), {
    recursive: true,
    filter(source) {
        if (path.basename(source).startsWith(".env")) {
            return false;
        }
        if (fs.lstatSync(source).isSymbolicLink()) {
            throw new Error(`Symbolic links are not allowed in public assets: ${path.relative(root, source)}`);
        }
        return true;
    },
});
fs.writeFileSync(path.join(dist, "index.html"), builtHtml);
buildSync({
    absWorkingDir: path.join(root, "frontend"),
    stdin: {
        contents: 'export { FileTree, prepareFileTreeInput, themeToTreeStyles } from "@pierre/trees";',
        resolveDir: path.join(root, "frontend"),
    },
    bundle: true,
    format: "esm",
    minify: true,
    outfile: path.join(dist, "assets", "js", "vendor", "file-tree.js"),
    legalComments: "linked",
});
const notices = [
    "@pierre/trees/LICENSE.md",
    "@pierre/trees/NOTICE.md",
    "preact/LICENSE",
    "preact-render-to-string/LICENSE",
];
fs.writeFileSync(
    path.join(dist, "assets", "js", "vendor", "file-tree-notices.txt"),
    notices.map((name) => `${name}\n\n${fs.readFileSync(path.join(dependencies, name), "utf8")}`).join("\n\n"),
);
console.log("Built public frontend in dist/");
