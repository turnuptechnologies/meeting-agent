import asyncio
import os
from playwright.async_api import async_playwright

PROFILE_DIR = os.path.join(os.path.dirname(__file__), "chrome-profile-save")
AUTH_OUT = os.path.join(os.path.dirname(__file__), "livekit-agent", "google_auth.json")

async def main():
    async with async_playwright() as pw:
        # launch_persistent_context keeps cookies/storage between runs.
        # Sign in once; subsequent runs can reuse the same profile dir.
        ctx = await pw.chromium.launch_persistent_context(
            PROFILE_DIR,
            headless=False,
            channel="chrome",
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-first-run",
                "--no-default-browser-check",
            ],
        )
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto("https://accounts.google.com/signin/v2/identifier?service=meet")
        print("Browser opened. Sign in as itisdevandmarketing@gmail.com.")
        print("Once you are FULLY signed in and see your Google account, press Enter here...")
        input()
        print("Saving auth state to", AUTH_OUT)
        await ctx.storage_state(path=AUTH_OUT)
        print("Done! You can now rebuild the Docker container.")
        await ctx.close()

asyncio.run(main())
