// The SDK client and its runtime child inherit the same Harness resource group.
import {phaseMark} from "./phase.mjs";
import {readFileSync, writeFileSync} from "node:fs";
import {join} from "node:path";
import {pathToFileURL} from "node:url";

const [source, profile] = process.argv.slice(2);
const {DeepSeekHarness} = await import(pathToFileURL(join(source, "packages/sdk/client/lib/index.js")));
const home = process.env.HOME;
const cfg = JSON.parse(readFileSync(join(home, "bridge.json"), "utf8"));
const harness = new DeepSeekHarness({
    dshBin: join(source, "apps/cli/lib/bin.js"), dshHome: process.env.DSH_HOME,
    profile, patches: [join(home, "profile.yml")], cwd: home, processCwd: home,
    provider: "edge", model: cfg.model, reasoningEffort: cfg.dsh.reasoning_effort,
});
try {
    const input = cfg.image ? [{type: "text", text: cfg.prompt}, cfg.image] : cfg.prompt;
    await harness.start();
    phaseMark("RS");
    const {finishReason} = await harness.run(input);
    phaseMark("D");
    if (finishReason !== "completed") throw new Error(String(finishReason));
} catch (error) {
    writeFileSync(join(home, "failure.code"), "dsh_error");
    throw error;
} finally {
    await harness.close();
}
