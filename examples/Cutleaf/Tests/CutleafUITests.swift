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
