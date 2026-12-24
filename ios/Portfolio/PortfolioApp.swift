import SwiftUI

@main
struct PortfolioApp: App {
    @State private var session = Session()
    @State private var lock = AppLock()
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(session)
                .environment(lock)
                .onChange(of: scenePhase, initial: true) { _, phase in
                    if phase == .background { lock.lock() }
                    guard phase == .active, session.isSignedIn else { return }
                    if lock.isLocked { Task { await lock.unlockAutomaticallyIfNeeded() } }
                    Task { await session.becameActive() }
                }
        }
    }
}

struct RootView: View {
    @Environment(Session.self) private var session
    @Environment(AppLock.self) private var lock
    @Environment(\.scenePhase) private var scenePhase
    @State private var shield = ShieldWindow()

    /// Covers the balances in the app switcher as well as while locked. The
    /// sign-in sheet makes the app inactive, so there is no cover before sign-in.
    private var shieldVisible: Bool {
        session.isSignedIn && (scenePhase != .active || lock.isLocked)
    }

    var body: some View {
        Group {
            if session.isSignedIn {
                MainTabs()
            } else {
                SignInView()
            }
        }
        .tint(Theme.accent)
        .animation(.default, value: session.isSignedIn)
        .onChange(of: shieldVisible, initial: true) { _, visible in
            shield.setVisible(visible) {
                ShieldView().environment(session).environment(lock).tint(Theme.accent)
            }
        }
    }
}

enum AppTab: String { case overview, networth, accounts, assets, activity }

struct MainTabs: View {
    @State private var tab = AppTab(rawValue: UserDefaults.standard.string(forKey: "PortfolioTab") ?? "") ?? .overview

    var body: some View {
        TabView(selection: $tab) {
            Tab("Overview", systemImage: "chart.pie", value: AppTab.overview) { Screen { OverviewView() } }
            Tab("Net Worth", systemImage: "chart.line.uptrend.xyaxis", value: AppTab.networth) { Screen { NetWorthView() } }
            Tab("Accounts", systemImage: "building.columns", value: AppTab.accounts) { Screen { AccountsView() } }
            Tab("Assets", systemImage: "square.stack.3d.up", value: AppTab.assets) { Screen { AssetsView() } }
            Tab("Activity", systemImage: "arrow.left.arrow.right", value: AppTab.activity) { Screen { ActivityView() } }
        }
    }
}

enum Route: Hashable {
    case account(Int)
    case asset(Int)
}

/// One tab: its own navigation stack, which can open any account or asset.
struct Screen<Content: View>: View {
    @ViewBuilder var content: Content

    var body: some View {
        NavigationStack {
            content.navigationDestination(for: Route.self) { route in
                switch route {
                case .account(let id): AccountDetailView(id: id)
                case .asset(let id): AssetDetailView(id: id)
                }
            }
        }
    }
}

struct PrivacyCover: View {
    var body: some View {
        ZStack {
            Rectangle().fill(.background)
            Image(systemName: "chart.pie.fill").font(.system(size: 48)).foregroundStyle(.secondary)
        }
        .ignoresSafeArea()
    }
}
