// Optional online check. Use Chrome for H.264/AAC support, including on Linux.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');

(async () => {
    const base = process.argv[2] || 'http://127.0.0.1:8197';
    const browser = await chromium.launch({ channel: 'chrome' });
    try {
        for (const [path, duration, cues] of [
            ['/', 58, 19],
            ['/docs/workers#process-isolation', 80, 26],
            ['/docs/1.1.0#single-use-video', 78, 23],
        ]) {
            const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
            page.setDefaultTimeout(15000);
            await page.route('https://www.googletagmanager.com/**', route => route.abort());
            const requests = [];
            page.on('request', req => {
                if (req.url().endsWith('.mp4')) requests.push(req);
            });
            await page.goto(base + path);
            const video = page.locator('video');
            assert.equal(requests.length, 0, 'MP4 fetched before play');
            await video.evaluate(el => { el.textTracks[0].mode = 'showing'; });
            if (path === '/') {
                await page.locator('#overview').click();
            } else {
                await page.locator('.video-preview button').click();
            }
            await page.waitForFunction(() => {
                const el = document.querySelector('video');
                return el.currentTime > 0.2 && !el.paused && el.textTracks[0].cues?.length;
            });
            assert.deepEqual(await video.evaluate(el => [el.duration, el.videoWidth, el.videoHeight,
                el.textTracks[0].cues.length]), [duration, 1080, 1350, cues]);
            assert(requests.length > 0);
            await video.evaluate(el => { el.currentTime = el.duration - 3; });
            await page.waitForFunction(() => {
                const el = document.querySelector('video');
                return !el.seeking && el.currentTime > el.duration - 2.8 && el.textTracks[0].activeCues.length;
            });
            if (path === '/') {
                await page.keyboard.press('Escape');
                await page.waitForFunction(() => !document.querySelector('#overview-player').open &&
                    document.querySelector('video').paused);
            }
            console.log(path, 'playback, captions and seeking passed');
            await page.close();
        }
    } finally {
        await browser.close();
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
