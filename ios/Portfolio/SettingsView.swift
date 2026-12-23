import SwiftUI

struct SettingsView: View {
    @Environment(Session.self) private var session
    @Environment(\.dismiss) private var dismiss
    @State private var connections = Query<Connections>()
    @State private var syncing: Int?
    @State private var error: String?

    var body: some View {
        NavigationStack {
            List {
                Section {
                    if let value = connections.value {
                        ForEach(value.items) { row($0, enabled: value.enabled) }
                        if value.items.isEmpty { Text("Nothing linked yet.").foregroundStyle(.secondary) }
                    } else if let message = connections.error {
                        Text(message).foregroundStyle(.secondary)
                    } else {
                        ProgressView()
                    }
                    Link(destination: session.baseURL.appending(path: "/").appending(fragment: "/connections")) {
                        Label("Link or Reconnect on the Website", systemImage: "safari")
                    }
                } header: {
                    Text("Connections")
                } footer: {
                    Text("Linked institutions sync on their own every few hours.")
                }
                Section {
                    LabeledContent("Signed in as", value: session.email ?? "—")
                    Button("Sign Out", role: .destructive) {
                        dismiss()
                        session.signOut()
                    }
                } footer: {
                    if let commit = Bundle.main.object(forInfoDictionaryKey: "GitCommitHash") as? String, !commit.isEmpty {
                        Text("Build \(commit)")
                    }
                }
            }
            .navigationTitle("Settings")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
            .errorAlert($error)
            .task(id: session.dataVersion) { await connections.load(session, "/api/plaid/items") }
        }
    }

    private func row(_ item: Connections.Item, enabled: Bool) -> some View {
        HStack {
            VStack(alignment: .leading, spacing: 2) {
                Text(item.institutionName ?? "Institution")
                Group {
                    if item.status == "login_required" {
                        Text("Sign-in needed").foregroundStyle(.orange)
                    } else if item.status != "ok" {
                        Text("Last sync failed").foregroundStyle(.orange)
                    } else if let date = Day.timestamp(item.lastSyncedAt) {
                        Text("\(item.accounts) accounts · synced \(date.formatted(.relative(presentation: .named)))").foregroundStyle(.secondary)
                    } else {
                        Text("\(item.accounts) accounts · not synced yet").foregroundStyle(.secondary)
                    }
                }
                .font(.footnote)
            }
            Spacer()
            if syncing == item.id {
                ProgressView()
            } else if enabled, item.status != "login_required" {
                Button("Sync", systemImage: "arrow.clockwise") { Task { await sync(item) } }
                    .labelStyle(.iconOnly)
                    .buttonStyle(.borderless)
                    .disabled(syncing != nil)
            }
        }
    }

    private func sync(_ item: Connections.Item) async {
        syncing = item.id
        defer { syncing = nil }
        do { try await session.change("POST", "/api/plaid/items/\(item.id)/sync") } catch { self.error = error.localizedDescription }
    }
}

private extension URL {
    func appending(fragment: String) -> URL {
        var components = URLComponents(url: self, resolvingAgainstBaseURL: false)
        components?.fragment = fragment
        return components?.url ?? self
    }
}
