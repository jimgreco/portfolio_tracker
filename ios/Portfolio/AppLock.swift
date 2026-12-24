import Foundation
import LocalAuthentication
import Observation

/// Face ID / passcode lock. The app starts locked and locks again whenever it
/// goes to the background.
@MainActor
@Observable
final class AppLock {
    #if DEBUG
    /// Simulator UI checks only: `-PortfolioSkipLock` starts unlocked. Never in release builds.
    private(set) var isLocked = !ProcessInfo.processInfo.arguments.contains("-PortfolioSkipLock")
    #else
    private(set) var isLocked = true
    #endif
    private(set) var isAuthenticating = false
    var message: String?
    /// One automatic Face ID prompt per lock. Cancelling it leaves the Unlock
    /// button, instead of prompting again each time the app becomes active
    /// (the system prompt itself makes the app inactive and active again).
    private var autoUnlockPending = true

    func lock() {
        if !isLocked { message = nil }
        isLocked = true
        autoUnlockPending = true
    }

    /// Called when the app becomes active: prompts for Face ID without a tap.
    func unlockAutomaticallyIfNeeded() async {
        guard isLocked, autoUnlockPending else { return }
        autoUnlockPending = false
        await unlock()
    }

    func unlock() async {
        guard isLocked, !isAuthenticating else { return }
        isAuthenticating = true
        defer { isAuthenticating = false }
        let context = LAContext()
        context.localizedFallbackTitle = "Use Passcode"
        var error: NSError?
        guard context.canEvaluatePolicy(.deviceOwnerAuthentication, error: &error) else {
            // No passcode on this device: there is nothing to check against.
            if (error as? LAError)?.code == .passcodeNotSet {
                message = "Set a passcode on this iPhone to lock your portfolio."
                isLocked = false
            } else {
                message = error?.localizedDescription
            }
            return
        }
        do {
            try await context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: "Unlock your portfolio")
            isLocked = false
            message = nil
        } catch {
            message = nil // cancelled; the lock screen offers to try again
        }
    }
}
