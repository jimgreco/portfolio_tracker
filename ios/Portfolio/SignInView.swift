import AuthenticationServices
import SwiftUI

struct SignInView: View {
    @Environment(Session.self) private var session
    @Environment(AppLock.self) private var lock
    @Environment(\.webAuthenticationSession) private var webAuthentication
    @State private var working = false

    var body: some View {
        VStack(spacing: 24) {
            Spacer()
            Image(systemName: "chart.pie.fill")
                .font(.system(size: 64))
                .foregroundStyle(Theme.accent)
            VStack(spacing: 8) {
                Text("Portfolio").font(.largeTitle.bold())
                Text("Your accounts, holdings and net worth in one place.")
                    .multilineTextAlignment(.center)
                    .foregroundStyle(.secondary)
            }
            Spacer()
            if let error = session.signInError {
                Text(error).font(.footnote).foregroundStyle(Theme.down).multilineTextAlignment(.center)
            }
            Button { Task { await signIn() } } label: {
                Text(working ? "Signing in…" : "Sign in with Google").frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent)
            .controlSize(.large)
            .disabled(working)
        }
        .padding(32)
    }

    private func signIn() async {
        working = true
        defer { working = false }
        let proof = SignInProof()
        do {
            let callback = try await webAuthentication.authenticate(
                using: session.signInURL(challenge: proof.challenge), callbackURLScheme: Session.callbackScheme)
            await session.finishSignIn(callback: callback, verifier: proof.verifier)
            if session.isSignedIn { await lock.unlock() }
        } catch let error as ASWebAuthenticationSessionError where error.code == .canceledLogin {
            session.signInError = nil
        } catch {
            session.signInError = error.localizedDescription
        }
    }
}

struct LockView: View {
    @Environment(AppLock.self) private var lock

    var body: some View {
        VStack(spacing: 20) {
            Spacer()
            Image(systemName: "lock.fill").font(.system(size: 48)).foregroundStyle(.secondary)
            Text("Portfolio is locked").font(.title2.bold())
            if let message = lock.message {
                Text(message).font(.footnote).foregroundStyle(.secondary).multilineTextAlignment(.center)
            }
            Button {
                Task { await lock.unlock() }
            } label: {
                Label("Unlock", systemImage: "faceid").frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent)
            .controlSize(.large)
            .disabled(lock.isAuthenticating)
            Spacer()
        }
        .padding(32)
    }
}
