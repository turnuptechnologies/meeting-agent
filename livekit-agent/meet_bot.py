"""
Headless Chromium that joins a Google Meet as a guest using a display name.
Browser is wired to the PulseAudio virtual devices created by entrypoint.sh:

  - Microphone input  ← virtual_mic (what the agent says will land here)
  - Speaker output    → virtual_speaker (what other people say is captured here)

The browser is launched with --use-fake-ui-for-media-stream so Chrome
auto-grants mic/cam permissions without a click.
"""

import asyncio
import logging
import os
from typing import Optional

from playwright.async_api import Browser, BrowserContext, Page, async_playwright

log = logging.getLogger("meet_bot")


CHROME_AUDIO_FLAGS = [
    "--use-fake-ui-for-media-stream",
    "--autoplay-policy=no-user-gesture-required",
    # Disable PipeWire capturer — container has no PipeWire, so Chrome must use ALSA/PulseAudio
    # Disable AEC/NS/AGC so agent audio isn't suppressed as echo
    "--disable-features=IsolateOrigins,site-per-process,WebRtcHybridAgcThenAEC,WebRtcAec3,WebRtcEchoCanceller3,WebRtcPipeWireCapturer",
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-blink-features=AutomationControlled",
    "--audio-service-sandbox-type=none",
    "--no-first-run",
    "--no-default-browser-check",
]

# JS injected before every page to strip audio processing from getUserMedia
# so Chrome's WebRTC sends raw PCM without AEC/NS/AGC filtering
_DISABLE_AUDIO_PROCESSING_JS = """
(function() {
    const origGUM = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
    navigator.mediaDevices.getUserMedia = async function(constraints) {
        if (constraints && constraints.audio) {
            const base = (typeof constraints.audio === 'object') ? constraints.audio : {};
            constraints.audio = Object.assign({}, base, {
                echoCancellation: false,
                noiseSuppression: false,
                autoGainControl: false,
                googEchoCancellation: false,
                googNoiseSuppression: false,
                googHighpassFilter: false,
                googAutoGainControl: false,
            });
        }
        return origGUM(constraints);
    };
})();
"""

# JS that intercepts getUserMedia and replaces the mic track with a WebSocket-fed
# AudioContext stream. Agent PCM frames arrive from the container's FastAPI server
# at ws://localhost:8080/ws/audio and are scheduled into an AudioContext at 48 kHz.
# This bypasses PulseAudio entirely for the agent→Meet audio path.
_AUDIO_INJECT_JS = """
(function() {
    const WS_URL = 'ws://localhost:8080/ws/audio';
    const SAMPLE_RATE = 48000;

    // Create the AudioContext and MediaStreamDestination once at page load
    const audioCtx = new AudioContext({ sampleRate: SAMPLE_RATE });
    const destNode = audioCtx.createMediaStreamDestination();
    const agentStream = destNode.stream;
    let nextStart = 0;

    function connectWS() {
        const ws = new WebSocket(WS_URL);
        ws.binaryType = 'arraybuffer';
        ws.onopen  = () => console.log('[bot-audio] WS connected');
        ws.onmessage = (event) => {
            if (!(event.data instanceof ArrayBuffer)) return;
            // Frames are s16le mono 48000 Hz from livekit AudioStream
            const int16   = new Int16Array(event.data);
            const float32 = new Float32Array(int16.length);
            for (let i = 0; i < int16.length; i++) float32[i] = int16[i] / 32768.0;

            const buffer = audioCtx.createBuffer(1, float32.length, SAMPLE_RATE);
            buffer.copyToChannel(float32, 0);

            const source = audioCtx.createBufferSource();
            source.buffer = buffer;
            source.connect(destNode);

            // Schedule sequentially so frames don't overlap or leave gaps
            const now = audioCtx.currentTime;
            if (nextStart < now) nextStart = now;
            source.start(nextStart);
            nextStart += buffer.duration;
        };
        ws.onclose = () => { console.log('[bot-audio] WS closed, reconnecting'); setTimeout(connectWS, 500); };
        ws.onerror = (e) => console.warn('[bot-audio] WS error', e);
    }

    connectWS();

    // Override getUserMedia so Meet uses our AudioContext stream as the mic
    const origGUM = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
    navigator.mediaDevices.getUserMedia = async function(constraints) {
        if (constraints && constraints.audio) {
            console.log('[bot-audio] getUserMedia intercepted — returning agent stream');
            if (audioCtx.state === 'suspended') {
                try { await audioCtx.resume(); } catch(e) {}
            }
            // If video is also requested, keep real video track
            if (constraints.video) {
                try {
                    const videoStream = await origGUM({ video: constraints.video });
                    return new MediaStream([
                        ...agentStream.getTracks(),
                        ...videoStream.getVideoTracks(),
                    ]);
                } catch(_) {}
            }
            return agentStream;
        }
        return origGUM(constraints);
    };

    window._botAudioCtx = audioCtx;
    console.log('[bot-audio] audio injection ready, AudioContext state:', audioCtx.state);
})();
"""

GOOGLE_AUTH_PATH = "/app/google_auth.json"


class MeetBot:
    def __init__(self, meet_url: str, display_name: str):
        self.meet_url = meet_url
        self.display_name = display_name
        self.stop_event = asyncio.Event()
        self._pw = None
        self._browser: Optional[Browser] = None
        self._ctx: Optional[BrowserContext] = None
        self._page: Optional[Page] = None
        self._admitted = asyncio.Event()
        self._left = asyncio.Event()

    async def start(self) -> None:
        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.launch(
            headless=False,
            args=CHROME_AUDIO_FLAGS,
        )
        # Load saved Google auth if available (captured via save_auth.py)
        storage_state = GOOGLE_AUTH_PATH if os.path.exists(GOOGLE_AUTH_PATH) else None
        if storage_state:
            log.info("loading Google auth from %s", storage_state)
        else:
            log.info("no Google auth found — joining as guest")
        self._ctx = await self._browser.new_context(
            viewport={"width": 1280, "height": 720},
            permissions=["microphone", "camera"],
            storage_state=storage_state,
        )
        # Inject before every page load so Meet's getUserMedia returns our WebSocket audio stream
        await self._ctx.add_init_script(_AUDIO_INJECT_JS)
        self._page = await self._ctx.new_page()

        log.info("navigating to %s", self.meet_url)
        await self._page.goto(self.meet_url, wait_until="domcontentloaded")
        # Give JS-rendered Meet UI time to paint
        await self._page.wait_for_timeout(3000)

        # If we landed on a Calendar page instead of Meet, extract the real Meet URL
        current_url = self._page.url
        log.info("current url after navigation: %s", current_url)
        if "meet.google.com" not in current_url:
            log.info("landed on non-Meet page (%s), looking for Meet link", current_url)
            try:
                meet_link = self._page.locator('a[href*="meet.google.com"]').first
                await meet_link.wait_for(state="visible", timeout=8000)
                meet_href = await meet_link.get_attribute("href")
                log.info("found Meet link: %s — navigating", meet_href)
                await self._page.goto(meet_href, wait_until="domcontentloaded")
                await self._page.wait_for_timeout(3000)
            except Exception:
                log.warning("could not find Meet link on page — proceeding anyway")

        # Debug screenshot so we can see what state the page is in
        try:
            await self._page.screenshot(path="/tmp/meet_debug.png")
            log.info("debug screenshot saved to /tmp/meet_debug.png")
        except Exception as e:
            log.warning("screenshot failed: %s", e)

        # Fail fast if the meeting is blocked / ended before we even try to join
        try:
            page_text = (await self._page.content()).lower()
            blocking_phrases = [
                "you can't join this video call",
                "you cannot join this video call",
                "meeting has ended",
                "call has ended",
                "invalid meeting code",
            ]
            for phrase in blocking_phrases:
                if phrase in page_text:
                    raise RuntimeError(f"Meet blocked at entry: '{phrase}' detected on page")
        except RuntimeError:
            raise
        except Exception:
            pass

        # Guest flow: type the display name, click "Ask to join"
        # Google Meet uses several different selectors across versions/locales
        NAME_SELECTORS = [
            'input[aria-label="Your name"]',
            'input[placeholder="Your name"]',
            'input[jsname="YPqjbf"]',
            'input[data-initial-value]',
            'input[type="text"]',
        ]
        filled = False
        for sel in NAME_SELECTORS:
            try:
                inp = self._page.locator(sel).first
                await inp.wait_for(state="visible", timeout=5000)
                await inp.fill(self.display_name)
                log.info("filled name field with selector: %s", sel)
                filled = True
                break
            except Exception:
                continue
        if not filled:
            log.info("no guest name field found — current url: %s", self._page.url)

        # Turn off camera only — mic must stay ON so the PulseAudio virtual_mic
        # device can route the agent's voice into Meet
        for label in ["Turn off camera"]:
            try:
                await self._page.get_by_role("button", name=label).click(timeout=2500)
            except Exception:
                pass

        # Click "Ask to join" / "Join now"
        for label in ["Ask to join", "Join now"]:
            try:
                await self._page.get_by_role("button", name=label).click(timeout=5000)
                log.info("clicked %s", label)
                break
            except Exception:
                continue

        # Watch for admission / removal in the background
        asyncio.create_task(self._watch_state())

    async def _watch_state(self) -> None:
        assert self._page is not None
        while not self.stop_event.is_set():
            try:
                content = await self._page.content()
            except Exception:
                await asyncio.sleep(2)
                continue

            lower = content.lower()
            if not self._admitted.is_set():
                if "leave call" in lower or "you're the only one here" in lower:
                    self._admitted.set()
                    log.info("admitted — call UI detected")

            if any(kw in lower for kw in ["you've been removed", "call ended", "meeting ended",
                                           "you can't join this video call", "you cannot join this video call"]):
                log.info("meeting ended / removed")
                self._left.set()
                self.stop_event.set()
                return

            await asyncio.sleep(3)

    async def wait_for_admit(self, timeout: float = 180) -> bool:
        try:
            await asyncio.wait_for(self._admitted.wait(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False

    async def unmute_mic(self) -> None:
        """Ensure the mic is on in the active call (Meet may have muted it in the green room)."""
        if self._page is None:
            return
        # Try to click "Turn on microphone" (mic is currently muted)
        try:
            btn = self._page.get_by_role("button", name="Turn on microphone")
            await btn.click(timeout=3000)
            log.info("microphone unmuted (was muted — clicked Turn on microphone)")
        except Exception:
            pass
        # Verify state and log WebRTC track info via JS
        try:
            result = await self._page.evaluate("""
                async () => {
                    const btns = Array.from(document.querySelectorAll('button[aria-label]'));
                    const muted = btns.find(b => b.getAttribute('aria-label').toLowerCase().includes('turn on mic'));
                    const live  = btns.find(b => b.getAttribute('aria-label').toLowerCase().includes('turn off mic'));
                    const micState = muted ? 'muted' : live ? 'live' : 'unknown';
                    // Check active audio tracks
                    let trackInfo = 'none';
                    try {
                        const stream = await navigator.mediaDevices.getUserMedia({audio: true, video: false});
                        const tracks = stream.getAudioTracks();
                        trackInfo = tracks.map(t => t.label + '|enabled:' + t.enabled + '|muted:' + t.muted).join(', ');
                        stream.getTracks().forEach(t => t.stop());
                    } catch(e) { trackInfo = 'err:' + e.message; }
                    return micState + ' | tracks: ' + trackInfo;
                }
            """)
            log.info("[MIC-DIAG] button=%s", result)
        except Exception as e:
            log.warning("mic JS diagnostic failed: %s", e)

    def request_stop(self) -> None:
        self.stop_event.set()

    async def stop(self) -> None:
        self.stop_event.set()
        try:
            if self._page:
                # Try to click hang-up gracefully
                try:
                    await self._page.get_by_role("button", name="Leave call").click(timeout=2500)
                except Exception:
                    pass
            if self._ctx:
                await self._ctx.close()
            if self._browser:
                await self._browser.close()
        finally:
            if self._pw:
                await self._pw.stop()
