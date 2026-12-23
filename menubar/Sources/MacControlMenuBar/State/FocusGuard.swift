import AppKit

/// Single gate for anything that could move keyboard focus (modal alerts, app activation).
/// Taking focus while the user types in another app drops keystrokes and aborts an in-progress
/// IME composition (Korean input in particular), so it is only allowed when this app already has it.
@MainActor
enum FocusGuard {
    /// True when keyboard input already goes to Mac Control. The MenuBarExtra popover can be a key
    /// panel without the app being "active", so a key window counts as well.
    static var ownsKeyboardFocus: Bool {
        let app = NSApplication.shared
        return app.isActive || app.windows.contains(where: \.isKeyWindow)
    }

    /// Brings the app forward for a modal alert, but only from our own key popover, never from another app.
    static func activateForModalIfAllowed() {
        guard !NSApplication.shared.isActive, ownsKeyboardFocus else { return }
        NSApplication.shared.activate(ignoringOtherApps: true)
    }
}
