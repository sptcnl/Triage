// /dev/components 스토리 페이지 라이트/다크 스크린샷 (일회성 검증 스크립트)
import { chromium } from "playwright";

const browser = await chromium.launch();
const ctx = await browser.newContext({ viewport: { width: 1000, height: 1400 } });
const page = await ctx.newPage();
const errors = [];
page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
page.on("pageerror", (e) => errors.push(String(e)));

await page.goto("http://localhost:5173/dev/components", { waitUntil: "networkidle" });
await page.waitForSelector("text=Stamp");
await page.screenshot({ path: "shot-light.png", fullPage: true });

// 수동 토글로 다크 전환
await page.click('button[title="라이트/다크 전환"]');
await page.waitForTimeout(300);
await page.screenshot({ path: "shot-dark.png", fullPage: true });

// 찍힘 애니메이션 재생 확인 (재생 직후 캡처)
await page.click("text=찍힘 다시 보기");
await page.waitForTimeout(60); // 120ms 애니메이션 중간
await page.screenshot({ path: "shot-slam-mid.png", clip: { x: 0, y: 0, width: 1000, height: 500 } });

// 목록·상세 페이지도 실 API로 확인
await page.goto("http://localhost:5173/", { waitUntil: "networkidle" });
await page.waitForSelector("text=CASE");
await page.screenshot({ path: "shot-list.png", fullPage: false });
await page.goto("http://localhost:5173/case/8", { waitUntil: "networkidle" });
await page.waitForSelector("text=4-FACET");
await page.screenshot({ path: "shot-case8.png", fullPage: true });

console.log("console errors:", errors.length ? errors : "(없음)");
await browser.close();
