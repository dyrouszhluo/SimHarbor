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
