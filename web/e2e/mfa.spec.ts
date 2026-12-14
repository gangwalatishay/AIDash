/** Two-factor sign-in through the real UI: enrol in Settings, sign out, sign in with a TOTP code and with a
 * recovery code. Codes are computed here with RFC 6238, like an authenticator app would. */
import { createHmac } from "node:crypto";
import { expect, test, type Page } from "@playwright/test";

function base32(s: string): Buffer {
  const alpha = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
  let bits = "";
  for (const ch of s.replace(/=+$/, "").toUpperCase()) bits += alpha.indexOf(ch).toString(2).padStart(5, "0");
  const out = [];
  for (let i = 0; i + 8 <= bits.length; i += 8) out.push(parseInt(bits.slice(i, i + 8), 2));
  return Buffer.from(out);
}
function totp(secret: string, offsetSteps = 0): string {
  const step = Math.floor(Date.now() / 1000 / 30) + offsetSteps;
  const msg = Buffer.alloc(8);
  msg.writeBigUInt64BE(BigInt(step));
  const mac = createHmac("sha1", base32(secret)).update(msg).digest();
  const off = mac[mac.length - 1] & 0x0f;
  return String((mac.readUInt32BE(off) & 0x7fffffff) % 1_000_000).padStart(6, "0");
}

const stamp = Date.now().toString(36);
const user = { email: `mfa-${stamp}@example.com`, password: "Mfa-secret-pass-42", name: "Mia Factor" };

async function signIn(page: Page) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(user.email);
  await page.getByLabel("Password").fill(user.password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Two-step verification" })).toBeVisible();
}

test("two-factor enrolment and sign-in", async ({ page }) => {
  await page.goto("/register");
  await page.getByLabel("Full name").fill(user.name);
  await page.getByLabel("Work email").fill(user.email);
  await page.getByLabel("Password", { exact: true }).fill(user.password);
  await page.getByRole("button", { name: "Create account" }).click();
  await page.getByLabel("Organization name").fill(`MFA Org ${stamp}`);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page).toHaveURL(/\/app\/[^/]+\/upload/);
  const orgPath = new URL(page.url()).pathname.replace(/\/upload$/, "");

  await page.goto(`${orgPath}/settings?tab=account`);
  await page.getByRole("button", { name: "Set up two-factor authentication" }).click();
  await expect(page.getByAltText("QR code for your authenticator app")).toBeVisible();
  const secret = await page.getByLabel("Copy setup key").inputValue();
  expect(secret).toMatch(/^[A-Z2-7]{32}$/);
  await page.getByLabel("2. Enter the 6-digit code it shows").fill(totp(secret));
  await page.getByRole("button", { name: "Turn on" }).click();
  const codes = (await page.getByRole("list", { name: "Recovery codes" }).innerText()).split(/\s+/).filter(Boolean);
  expect(codes).toHaveLength(10);

  // sign out, then password + authenticator code
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/(login)?$/);
  await signIn(page);
  await page.getByLabel("Authentication code").fill("000000");
  await page.getByRole("button", { name: "Verify" }).click();
  await expect(page.getByText("That code isn't valid")).toBeVisible();
  await page.getByLabel("Authentication code").fill(totp(secret, 1)); // the enrolment step is already used
  await page.getByRole("button", { name: "Verify" }).click();
  await expect(page).toHaveURL(/\/app\//);

  // a recovery code works as the second factor
  await page.getByRole("button", { name: "Sign out" }).click();
  await signIn(page);
  await page.getByRole("button", { name: "Use a recovery code" }).click();
  await page.getByLabel("Recovery code").fill(codes[0]);
  await page.getByRole("button", { name: "Verify" }).click();
  await expect(page).toHaveURL(/\/app\//);
  await expect(page.getByText(/Signed in with a recovery code\. 9 left/)).toBeVisible();
});
