// The SDK client and its runtime child inherit the same Harness resource group.
import {readFileSync} from "node:fs";
import {join} from "node:path";
import {pathToFileURL} from "node:url";

const [source, profile] = process.argv.slice(2);
const {DeepSeekHarness} = await import(pathToFileURL(join(source, "packages/sdk/client/lib/index.js")));
const home = process.env.HOME;
const cfg = JSON.parse(readFileSync(join(home, "bridge.json"), "utf8"));
const harness = new DeepSeekHarness({
    dshBin: join(source, "apps/cli/lib/bin.js"), dshHome: process.env.DSH_HOME,
    profile, patches: [join(home, "profile.yml")], cwd: home, processCwd: home,
    provider: "edge", model: cfg.model,
});
try {
    const result = await harness.run(cfg.prompt);
    const reason = result.events.findLast(e => e.type === "turn/end")?.data.reason;
    if (reason?.kind !== "completed") throw new Error(JSON.stringify(reason));
} finally {
    await harness.close();
}
