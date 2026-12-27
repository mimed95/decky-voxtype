import deckyPlugin from "@decky/rollup";

const config = deckyPlugin();
// Release archives don't contain source maps. Keep them for local debugging.
config.output.sourcemap = process.env.ROLLUP_WATCH === "true";
export default config;
