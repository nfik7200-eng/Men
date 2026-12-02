import css from "./tokens.css?raw";
import { contrastRatio, readTokens } from "./contrast";

it("computes WCAG ratios", () => {
  expect(contrastRatio("#ffffff", "#000000")).toBeCloseTo(21, 1);
  expect(contrastRatio("#777777", "#ffffff")).toBeCloseTo(4.48, 2);
});
function token(tokens: Record<string, string>, name: string): string {
  const value = tokens[name];
  if (value === undefined) throw new Error(`token ${name} is missing from tokens.css`);
  return value;
}

it("keeps text tokens >= 4.5:1 and control borders >= 3:1 on both surfaces", () => {
  const t = readTokens(css);
  for (const bg of ["--surface", "--surface-2"]) {
    for (const fg of ["--text", "--muted", "--faint", "--accent", "--ok", "--warn", "--bad", "--info", "--attention"])
      expect(contrastRatio(token(t, fg), token(t, bg)), `${fg} on ${bg}`).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(token(t, "--control-border"), token(t, bg))).toBeGreaterThanOrEqual(3);
  }
});
