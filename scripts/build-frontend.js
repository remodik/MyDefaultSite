const fs = require("node:fs");
const path = require("node:path");
const { buildSync } = require("../frontend/node_modules/esbuild");
const { headers: deploymentHeaders } = require("../vercel.json");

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
const cloudflareHeaders = deploymentHeaders.map(({ source, headers }) => {
    const pattern = source.replace("/(.*)", "/*").replace("/:path*", "/*");
    const lines = headers.map(({ key, value }) => `  ${key}: ${value}`);
    return [pattern, ...lines].join("\n");
});
fs.writeFileSync(path.join(dist, "_headers"), cloudflareHeaders.join("\n\n") + "\n");
const vendorModules = {
    "file-tree": 'export { FileTree, prepareFileTreeInput, themeToTreeStyles } from "@pierre/trees";',
    "vault-editor": [
        'export { basicSetup } from "codemirror";',
        'export { EditorState } from "@codemirror/state";',
        'export { EditorView } from "@codemirror/view";',
        'export { markdown } from "@codemirror/lang-markdown";',
        'export { oneDark } from "@codemirror/theme-one-dark";',
    ].join("\n"),
    "vault-force": 'export * from "d3-force";',
};
const vaultPackages = new Set();
for (const [name, contents] of Object.entries(vendorModules)) {
    const result = buildSync({
        absWorkingDir: path.join(root, "frontend"),
        stdin: { contents, resolveDir: path.join(root, "frontend") },
        bundle: true,
        format: "esm",
        minify: true,
        outfile: path.join(dist, "assets", "js", "vendor", `${name}.js`),
        legalComments: "linked",
        metafile: true,
    });
    if (name.startsWith("vault-")) {
        for (const input of Object.keys(result.metafile.inputs)) {
            const packageName = input.match(/^node_modules\/((?:@[^/]+\/)?[^/]+)\//)?.[1];
            if (packageName) vaultPackages.add(packageName);
        }
    }
}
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
const vaultNotices = [...vaultPackages].sort().flatMap((name) => {
    const directory = path.join(dependencies, name);
    return fs.readdirSync(directory).filter((file) => /^LICENSE(?:\.|$)/i.test(file)).map((file) =>
        `${name}/${file}\n\n${fs.readFileSync(path.join(directory, file), "utf8")}`);
});
fs.writeFileSync(path.join(dist, "assets", "js", "vendor", "vault-notices.txt"), vaultNotices.join("\n\n"));
console.log("Built public frontend in dist/");
