#!/usr/bin/env python3
"""Exercise on-canvas Studio comments without building an app or connecting devices."""

from argparse import ArgumentParser
from base64 import b64encode
from functools import partial
from http.server import ThreadingHTTPServer
import os
from struct import pack
from threading import Thread
from urllib.parse import urlsplit
from zlib import compress, crc32

from playwright.sync_api import expect, sync_playwright

from review_inbox import STUDIO, QuietStatic


SESSION = "a" * 32
EXPECTED = "按钮改成蓝色\n并居中"
HOSTILE = "<img src=x onerror=window.pwned=1>"
WIDTH, HEIGHT = 390, 844


def screen_image():
    def chunk(kind, data):
        return pack(">I", len(data)) + kind + data + pack(">I", crc32(kind + data))

    header = chunk(b"IHDR", pack(">IIBBBBB", WIDTH, HEIGHT, 8, 0, 0, 0, 0))
    pixels = (b"\0" + b"\xd0" * WIDTH) * HEIGHT
    return b"\x89PNG\r\n\x1a\n" + header + chunk(b"IDAT", compress(pixels)) + chunk(b"IEND", b"")


SCREEN = screen_image()
NODES = [
    {"index": 0, "parent": None, "bounds": [0, 0, WIDTH, HEIGHT], "class": "UIWindow", "identifier": "", "label": ""},
    {"index": 1, "parent": 0, "bounds": [130, 390, 260, 450], "class": "UIButton",
     "identifier": "finishLesson", "label": "完成课程"},
]


class Mock:
    def __init__(self, page, running=True):
        self.requests, self.cards, self.fail_create = [], {}, False
        self.sessions = [{
            "id": SESSION, "name": "iPhone · 相机测试", "model": "iphone", "demo": True, "state": "running",
            "stage": "running", "allowPreview": True,
            "media": {"camera": "off", "microphone": "off", "active": False},
        }] if running else []
        page.route("**/api/**", self.reply)

    def sent(self, name):
        return [args for action, args in self.requests if action == name]

    def add(self, number, **fields):
        card_id = str(number) * 32
        self.cards[card_id] = {
            "cardId": card_id, "number": number, "revision": 1, "state": "pending", "expected": f"评论 {number}",
            "points": [{"x": .3, "y": .45}, {"x": .7, "y": .55}],
            "target": {"model": "iphone", "demo": True, "sessionId": SESSION}, **fields,
        }
        return self.cards[card_id]

    def reply(self, route):
        path = urlsplit(route.request.url).path
        if path.startswith("/api/preview/"):
            return route.fulfill(content_type="image/jpeg", body=SCREEN)
        name = path.rsplit("/", 1)[-1]
        args = route.request.post_data_json or {}
        self.requests.append((name, args))
        status, data = 200, {}
        if name == "info":
            data = {"projectId": "review-canvas", "projectName": "圈选夹具"}
        elif name == "layout":
            data = {"layout": None}
        elif name == "list":
            data = {"sessions": self.sessions}
        elif name == "devices_list":
            data = {"devices": []}
        elif name == "agent_state":
            data = {"ok": False, "error": {"code": "LAB_TARGET_ONLY"}}
        elif name == "review_freeze":
            data = {"frame": {
                "frameId": f"{len(self.sent(name)):032x}", "mimeType": "image/png",
                "data": b64encode(SCREEN).decode(), "width": WIDTH, "height": HEIGHT, "unit": "pt",
                "platform": "ios", "package": "dev.example.local", "nodes": NODES, "consistency": "sameTurn",
                "capturedAt": 1_800_000_000_000,
            }}
        elif name == "review_create":
            if self.fail_create:
                status, data = 500, {"error": {"code": "STORE", "message": "磁盘已满，评论未保存。"}}
            else:
                number = len(self.cards) + 1
                card = self.add(number, expected=args["expected"], points=args["selection"]["points"])
                data = {"card": {**card, "ref": f"touchrig://review/{card['cardId']}"}}
        elif name == "review_list":
            data = {"cards": list(self.cards.values()), "hasMore": False}
        elif name == "review_resolve":
            self.cards.pop(args["cardId"], None)
        route.fulfill(status=status, json={"ok": status == 200, **data})


def image_box(page, model="phone"):
    """The displayed app picture inside a device, excluding object-fit letterboxing."""
    return page.locator(f".device.{model} .device-screen").first.evaluate("""screen => {
      const image = screen.querySelector('.review-image') || screen.querySelector('.live-image:not([hidden])');
      if (!image?.naturalWidth) return screen.getBoundingClientRect().toJSON();
      const box = image.getBoundingClientRect();
      const scale = Math.min(box.width / image.naturalWidth, box.height / image.naturalHeight);
      const width = image.naturalWidth * scale, height = image.naturalHeight * scale;
      return {x: box.x + (box.width - width) / 2, y: box.y + (box.height - height) / 2, width, height};
    }""")


def inside_viewport(page, selector):
    expect(page.locator(selector)).to_be_visible()
    box = page.locator(selector).bounding_box()
    area = page.locator("#viewport").bounding_box()
    window = page.viewport_size
    assert box["x"] >= max(0, area["x"]) and box["y"] >= max(0, area["y"]), (selector, box, area)
    assert box["x"] + box["width"] <= min(window["width"], area["x"] + area["width"]) + .5, (selector, box, area)
    assert box["y"] + box["height"] <= min(window["height"], area["y"] + area["height"]) + .5, (selector, box, area)


def pin_at_selection(page, pin, points, model="phone"):
    """Wait until the bubble's lower corner sits on the selection's top right."""
    right = max(point["x"] for point in points)
    top = min(point["y"] for point in points)
    for _ in range(40):
        image, box = image_box(page, model), pin.bounding_box()
        dx = box["x"] + 6 - (image["x"] + right * image["width"])
        dy = box["y"] + 22 - (image["y"] + top * image["height"])
        if abs(dx) < 2 and abs(dy) < 2:
            return box
        page.wait_for_timeout(100)
    raise AssertionError(f"Bubble is off its selection by ({dx:.1f}, {dy:.1f}).")


def drag(page, start=(.28, .43), end=(.72, .56)):
    expect(page.locator(".device.phone .review-image")).to_be_visible()
    image = image_box(page)
    page.mouse.move(image["x"] + start[0] * image["width"], image["y"] + start[1] * image["height"])
    page.mouse.down()
    page.mouse.move(image["x"] + end[0] * image["width"], image["y"] + end[1] * image["height"], steps=5)
    page.mouse.up()
    expect(page.locator("#review-composer")).to_be_visible()
    expect(page.locator("#review-expected")).to_be_focused()


def enter(page, url):
    page.goto(url)
    expect(page.locator("#connection")).to_contain_text("本地已连接")


def annotate(page):
    page.locator('[data-review-mode="annotate"]').click()


def desktop(page, url):
    mock = Mock(page)
    enter(page, url)
    expect(page.locator(".device.phone .live-image")).to_be_visible()
    assert not mock.sent("review_freeze")
    annotate(page)
    expect(page.locator(".device.phone .review-image")).to_be_visible()
    assert mock.sent("review_freeze") == [{"sessionId": SESSION, "allowPreview": True}]
    expect(page.locator("#review-panel")).to_be_hidden()
    expect(page.locator("#review-hint")).to_contain_text("拖动框出")

    drag(page)
    expect(page.locator("#review-picked")).to_contain_text("完成课程")
    expect(page.locator("#review-panel")).to_be_hidden()
    inside_viewport(page, "#review-composer")
    composer = page.locator("#review-composer").bounding_box()
    image = image_box(page)
    left, right = image["x"] + .28 * image["width"], image["x"] + .72 * image["width"]
    gap = min(abs(composer["x"] - right), abs(composer["x"] + composer["width"] - left))
    assert gap <= 16, f"Composer is {gap}px away from the selection."
    assert abs(composer["y"] - (image["y"] + .43 * image["height"])) < 4

    field = page.locator("#review-expected")
    field.fill("取消的文字")
    field.press("Escape")
    expect(page.locator("#review-composer")).to_be_hidden()
    expect(page.locator(".review-markup > *")).to_have_count(0)

    drag(page)
    field.fill("按钮改成蓝色")
    field.press("Shift+Enter")
    field.press_sequentially("并居中")
    expect(field).to_have_value(EXPECTED)
    for extra in ({"isComposing": True}, {"keyCode": 229}):
        field.evaluate("""(el, extra) => el.dispatchEvent(new KeyboardEvent('keydown',
          {key: 'Enter', bubbles: true, cancelable: true, ...extra}))""", extra)
    assert not mock.sent("review_create")

    mock.fail_create = True
    field.press("Enter")
    expect(page.locator("#review-composer-error")).to_have_text("磁盘已满，评论未保存。")
    expect(field).to_have_value(EXPECTED)
    expect(page.locator(".review-pin")).to_have_count(0)

    page.evaluate("""() => {
      window.handed = [];
      window.studioAgent = {sendReview: async card => {
        window.handed.push(card);
        if (window.handoff === 'throw') throw new Error('offline');
        return window.handoff === 'yes';
      }};
    }""")
    mock.fail_create = False
    field.press("Enter")
    pin = page.locator("#review-pins .review-pin")
    expect(pin).to_have_attribute("data-state", "pending")
    first, body = mock.sent("review_create")
    assert first == body, "A retry must reuse the request."
    assert set(body) == {"frameId", "selection", "expected", "submit", "requestId"}, body
    assert body["frameId"] == f"{1:032x}" and body["expected"] == EXPECTED and body["submit"] is True
    assert len(body["requestId"]) == 32
    selection = body["selection"]
    assert set(selection) == {"kind", "points"} and selection["kind"] == "rect", selection
    for point, target in zip(selection["points"], ((.28, .43), (.72, .56))):
        assert abs(point["x"] - target[0]) < .01 and abs(point["y"] - target[1]) < .01, selection
    expect(page.locator("#review-composer")).to_be_hidden()
    expect(page.locator("#notice")).to_have_text("评论 #1 已保存，Agent 下一轮会读到。")
    handed = page.evaluate("window.handed")
    assert handed == [{"cardId": "1" * 32, "number": 1, "ref": "touchrig://review/" + "1" * 32,
                       "expected": EXPECTED}], handed

    for number, handoff, notice in ((2, "throw", "已保存，Agent 下一轮会读到"), (3, "yes", "已交给 Agent")):
        page.evaluate("value => { window.handoff = value; }", handoff)
        drag(page, (.2, .1 * number), (.4, .1 * number + .05))
        field.fill(f"第 {number} 条")
        field.press("Enter")
        expect(page.locator("#notice")).to_contain_text(f"评论 #{number} {notice}")
        expect(pin).to_have_count(number)
    for number in (2, 3):
        del mock.cards[str(number) * 32]
    expect(pin).to_have_count(1)

    before = pin_at_selection(page, pin, selection["points"])
    page.locator("#zoom-in").click()
    zoomed = pin_at_selection(page, pin, selection["points"])
    page.mouse.move(120, 500)
    page.mouse.down(button="middle")
    page.mouse.move(190, 540, steps=4)
    page.mouse.up(button="middle")
    panned = pin_at_selection(page, pin, selection["points"])
    assert zoomed != before and abs(panned["x"] - zoomed["x"] - 70) < 2 and abs(panned["y"] - zoomed["y"] - 40) < 2

    card = mock.cards["1" * 32]
    card.update(state="working", revision=2)
    expect(pin).to_have_attribute("data-state", "working")
    card.update(state="needsEvidence", revision=3, expected=HOSTILE, note="<b>缺少截图</b>")
    expect(pin).to_have_attribute("data-state", "needsEvidence")
    pin.click()
    bubble = page.locator("#review-bubble")
    inside_viewport(page, "#review-bubble")
    expect(page.locator("#review-bubble-title")).to_have_text("#1 · 需要补充信息")
    expect(page.locator("#review-bubble-text")).to_have_text(HOSTILE)
    expect(page.locator("#review-bubble-note")).to_have_text("Agent：<b>缺少截图</b>")
    expect(bubble.locator("img, b")).to_have_count(0)
    assert page.evaluate("window.pwned === undefined")
    page.locator("#review-bubble-resolve").click()
    expect(pin).to_have_count(0)
    expect(bubble).to_be_hidden()
    [resolved] = mock.sent("review_resolve")
    assert resolved.pop("requestId")
    assert resolved == {"cardId": "1" * 32, "revision": 3, "note": ""}, resolved

    # The Agent closes a comment: the open list no longer returns it.
    mock.add(4)
    expect(pin).to_have_count(1)
    del mock.cards["4" * 32]
    expect(pin).to_have_count(0)
    expect(page.locator("#notice")).to_have_text("评论 #4 已处理。")
    assert all(args == {"open": True, "limit": 50} for args in mock.sent("review_list"))

    # Cards follow their device model. A serial target with no matching device stays hidden.
    mock.add(5, target={"model": "ipad", "demo": True})
    mock.add(6, target={"model": "android", "serial": "emulator-5554"})
    expect(pin).to_have_count(2)
    ipad = page.locator('.review-pin[aria-label^="评论 #5"]')
    pin_at_selection(page, ipad, mock.cards["5" * 32]["points"], "tablet")
    expect(page.locator('.review-pin[aria-label^="评论 #6"]')).to_be_hidden()


def mobile(page, url):
    mock = Mock(page)
    enter(page, url)
    expect(page.locator(".device.phone .live-image")).to_be_visible()
    annotate(page)
    drag(page)
    expect(page.locator("#review-panel")).to_be_hidden()
    inside_viewport(page, "#review-composer")
    page.locator("#review-expected").fill("缩小间距")
    page.locator("#review-submit").click()
    pin = page.locator(".review-pin")
    expect(pin).to_have_attribute("data-state", "pending")
    pin.click()
    inside_viewport(page, "#review-bubble")
    page.locator("#review-bubble-close").click()
    expect(page.locator("#review-bubble")).to_be_hidden()
    # Selections against each edge must not push the composer off screen.
    for start, end in (((.02, .02), (.2, .08)), ((.8, .9), (.99, .99))):
        drag(page, start, end)
        inside_viewport(page, "#review-composer")
        page.locator("#review-clear-comment").click()


def unstarted(page, url):
    mock = Mock(page, running=False)
    enter(page, url)
    annotate(page)
    expect(page.locator("#review-hint")).to_contain_text("启动应用后就能在画面上圈选")
    expect(page.locator("#review-start")).to_have_text("启动会话")
    expect(page.locator("#review-start")).to_be_enabled()
    inside_viewport(page, "#review-hint")
    expect(page.locator("#review-panel")).to_be_hidden()
    expect(page.locator("#review-composer")).to_be_hidden()
    assert not mock.sent("review_freeze") and not mock.sent("start")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", default=os.environ.get("APPLOOP_STUDIO_CHROMIUM"),
                        help="Path to Chrome if Playwright Chromium is unavailable")
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietStatic, directory=STUDIO)) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/#token=mock-review-canvas-token"
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(executable_path=args.chrome or None)
                for scenario, width, height in [(desktop, 1440, 900), (mobile, 390, 844), (unstarted, 1440, 900),
                                                (unstarted, 390, 844)]:
                    context = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
                    page = context.new_page()
                    page.set_default_timeout(12_000)
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    # The one deliberate failed save is the only error Chromium may report.
                    page.on("console", lambda message: errors.append(message.text) if message.type == "error"
                            and not message.location.get("url", "").endswith("/api/review_create") else None)
                    scenario(page, url)
                    assert not errors, errors
                    context.close()
                    print(f"{scenario.__name__} {width}x{height}: passed")
        finally:
            server.shutdown()


if __name__ == "__main__":
    main()
