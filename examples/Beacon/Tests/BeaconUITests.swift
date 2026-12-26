import XCTest

final class BeaconUITests: XCTestCase {
    @MainActor
    func testBookmarkSurvivesRelaunch() {
        let app = XCUIApplication()
        app.launch()
        let save = app.buttons["place.save"]
        XCTAssertTrue(save.waitForExistence(timeout: 10))
        let original = save.label
        save.tap()
        let after = save.label
        XCTAssertNotEqual(original, after)
        app.terminate()
        app.launch()
        XCTAssertTrue(save.waitForExistence(timeout: 10))
        XCTAssertEqual(save.label, after)
        save.tap()
        XCTAssertEqual(save.label, original)
    }

    @MainActor
    func testJournalEntry() {
        let app = XCUIApplication()
        app.launch()
        let journal = app.buttons["journal.toggle"]
        XCTAssertTrue(journal.waitForExistence(timeout: 10))
        journal.tap()
        let field = app.textFields["journal.note"]
        XCTAssertTrue(field.waitForExistence(timeout: 5))
        field.tap()
        field.typeText("Sea breeze")
        XCTAssertEqual(app.staticTexts["journal.preview"].label, "Sea breeze")
    }
}
