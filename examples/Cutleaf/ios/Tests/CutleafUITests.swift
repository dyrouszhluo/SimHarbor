import XCTest

@MainActor
final class CutleafUITests: XCTestCase {
    func editor() -> XCUIApplication {
        let app = XCUIApplication()
        app.launch()
        XCTAssertTrue(app.descendants(matching: .any)["tool.split"].waitForExistence(timeout: 15))
        return app
    }

    func testTrimUndoAndRedo() {
        let app = editor()
        let elements = app.descendants(matching: .any)
        XCTAssertEqual(elements["time.duration"].label, "00:08.00")
        elements["tool.split"].tap()
        elements["tool.trim"].tap()
        elements["trim.end.minus"].tap()
        XCTAssertEqual(elements["time.duration"].label, "00:07.50")
        elements["edit.undo"].tap()
        XCTAssertEqual(elements["time.duration"].label, "00:08.00")
        elements["edit.redo"].tap()
        XCTAssertEqual(elements["time.duration"].label, "00:07.50")
    }

    func testSpeedOneAndThreeQuartersAndReset() {
        let app = editor()
        let elements = app.descendants(matching: .any)
        let duration = elements["time.duration"]

        func expectDuration(_ label: String) {
            let predicate = NSPredicate(format: "label == %@", label)
            let update = XCTNSPredicateExpectation(predicate: predicate, object: duration)
            XCTAssertEqual(XCTWaiter.wait(for: [update], timeout: 10), .completed, "Expected \(label)")
        }

        expectDuration("00:08.00")
        elements["tool.speed"].tap()
        for id in ["speed.0.5x", "speed.0.75x", "speed.1x", "speed.1.25x",
                   "speed.1.5x", "speed.1.75x", "speed.2x"] {
            let option = elements[id]
            XCTAssertTrue(option.waitForExistence(timeout: 5) && option.isHittable, id)
        }
        elements["speed.1.75x"].tap()
        expectDuration("00:04.57")
        elements["speed.1x"].tap()
        expectDuration("00:08.00")
    }

    private func assertExportDimensions(_ expected: String, in app: XCUIApplication,
                                        file: StaticString = #filePath, line: UInt = #line) {
        let summary = app.staticTexts["export.summary"]
        guard summary.waitForExistence(timeout: 5) else {
            XCTFail("Missing export.summary for \(expected)", file: file, line: line)
            return
        }
        let label = summary.label
        let fields = label.components(separatedBy: "·")
        guard fields.count == 3 else {
            XCTFail("Unexpected export summary: \(label)", file: file, line: line)
            return
        }
        XCTAssertEqual(fields[1].trimmingCharacters(in: .whitespacesAndNewlines), expected,
                       "Observed export summary: \(label)", file: file, line: line)
    }

    func testClassicCropUndoRedoAndExport() {
        let app = editor()
        let elements = app.descendants(matching: .any)

        func expectSelected(_ option: XCUIElement) {
            let predicate = NSPredicate(format: "selected == true")
            let update = XCTNSPredicateExpectation(predicate: predicate, object: option)
            XCTAssertEqual(XCTWaiter.wait(for: [update], timeout: 5), .completed, option.identifier)
        }

        elements["tool.crop"].tap()
        for id in ["original", "landscape", "square", "portrait", "feed", "classic"] {
            let option = elements["crop." + id]
            let ready = NSPredicate(format: "exists == true AND hittable == true")
            let update = XCTNSPredicateExpectation(predicate: ready, object: option)
            XCTAssertEqual(XCTWaiter.wait(for: [update], timeout: 5), .completed, id)
        }

        let feed = elements["crop.feed"]
        let classic = elements["crop.classic"]
        feed.tap()
        expectSelected(feed)
        classic.tap()
        expectSelected(classic)
        elements["edit.undo"].tap()
        expectSelected(feed)
        elements["edit.redo"].tap()
        expectSelected(classic)

        elements["edit.export"].tap()
        let done = elements["export.done"]
        XCTAssertTrue(done.waitForExistence(timeout: 50))
        assertExportDimensions("960 × 720", in: app)
        done.tap()
        XCTAssertTrue(elements["player.play"].waitForExistence(timeout: 7))
    }

    func testPortraitHDExport() {
        let app = editor()
        let elements = app.descendants(matching: .any)
        elements["tool.crop"].tap()
        let portrait = elements["crop.portrait"]
        XCTAssertTrue(portrait.waitForExistence(timeout: 5) && portrait.isHittable)
        portrait.tap()
        let selected = XCTNSPredicateExpectation(predicate: NSPredicate(format: "selected == true"), object: portrait)
        XCTAssertEqual(XCTWaiter.wait(for: [selected], timeout: 5), .completed)

        elements["edit.export"].tap()
        let done = elements["export.done"]
        XCTAssertTrue(done.waitForExistence(timeout: 50))
        assertExportDimensions("720 × 1280", in: app)
        done.tap()
        XCTAssertTrue(elements["player.play"].waitForExistence(timeout: 7))
    }

    func testSquareExport() {
        let app = editor()
        let elements = app.descendants(matching: .any)
        elements["tool.crop"].tap()
        elements["crop.square"].tap()
        elements["tool.speed"].tap()
        elements["speed.2x"].tap()
        XCTAssertEqual(elements["time.duration"].label, "00:04.00")
        elements["edit.export"].tap()
        XCTAssertTrue(elements["export.done"].waitForExistence(timeout: 50))
        elements["export.done"].tap()
        XCTAssertTrue(elements["player.play"].waitForExistence(timeout: 7))
    }
}
