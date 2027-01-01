import SwiftUI

struct ActivityView: View {
    @Environment(Session.self) private var session
    @State private var activity = Query<ActivityPage>()
    @State private var accounts = Query<AccountList>()
    @State private var accountId: Int?
    @State private var kind: String?
    @State private var search = ""
    @State private var term = ""
    @State private var limit = 100
    @State private var adding = false
    @State private var error: String?

    private var path: String {
        API.path("/api/activity", ["limit": "\(limit)", "account_id": accountId.map(String.init), "kind": kind, "q": term])
    }

    var body: some View {
        Loaded(query: activity, retry: load) { page in
            List {
                if !page.totals.isEmpty, term.isEmpty {
                    Section(kind == nil ? "All time" : "\(kind ?? ""), all time") {
                        ForEach(page.buckets.filter { page.totals[$0] != nil }, id: \.self) { bucket in
                            LabeledContent(bucket) { Text(Format.money(page.totals[bucket])).monospacedDigit() }
                        }
                    }
                }
                ForEach(months(page.rows), id: \.month) { group in
                    Section(Day.period(group.month)) {
                        ForEach(group.rows) { row in
                            TransactionRow(transaction: row, showAccount: accountId == nil)
                                .swipeActions {
                                    if row.source == "manual" {
                                        Button("Delete", role: .destructive) { Task { await delete(row) } }
                                    }
                                }
                        }
                    }
                }
                if page.rows.count < page.total {
                    if limit < 1000 {
                        Button("Show More") { limit = min(limit + 200, 1000) }.disabled(activity.isLoading)
                    } else {
                        Text("Showing \(page.rows.count) of \(page.total). Search or filter to see older ones.")
                            .font(.footnote).foregroundStyle(.secondary)
                    }
                }
            }
            .overlay {
                if page.rows.isEmpty { ContentUnavailableView("No activity", systemImage: "arrow.left.arrow.right") }
            }
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Menu("Filter", systemImage: kind == nil && accountId == nil ? "line.3.horizontal.decrease" : "line.3.horizontal.decrease.circle.fill") {
                        Picker("Type", selection: $kind) {
                            Text("All types").tag(String?.none)
                            ForEach(page.buckets, id: \.self) { Text($0).tag(String?.some($0)) }
                        }
                        Picker("Account", selection: $accountId) {
                            Text("All accounts").tag(Int?.none)
                            ForEach((accounts.value?.accounts ?? []).sorted(by: Account.inOrder)) { Text($0.label).tag(Int?.some($0.id)) }
                        }
                        .pickerStyle(.menu)
                    }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Add Entry", systemImage: "plus") { adding = true }
                }
            }
        }
        .navigationTitle("Activity")
        .searchable(text: $search, prompt: "Ticker or description")
        .sheet(isPresented: $adding) { TransactionForm(accounts: accounts.value?.accounts ?? []) }
        .errorAlert($error)
        .task(id: search) {
            // Wait for a pause in typing.
            if search.trimmed != term { try? await Task.sleep(for: .milliseconds(350)) }
            if !Task.isCancelled { term = search.trimmed }
        }
        .task(id: "\(path) \(session.dataVersion)") { await activity.load(session, path) }
        .task(id: session.dataVersion) { await accounts.load(session, "/api/accounts") }
        .refreshes(load)
    }

    private func load() async { await activity.load(session, path) }

    private func months(_ rows: [Transaction]) -> [(month: String, rows: [Transaction])] {
        Dictionary(grouping: rows) { String($0.day.prefix(7)) }
            .map { (month: $0.key, rows: $0.value) }
            .sorted { $0.month > $1.month }
    }

    private func delete(_ row: Transaction) async {
        do { try await session.change("DELETE", "/api/activity/\(row.id)") } catch { self.error = error.localizedDescription }
    }
}

struct TransactionRow: View {
    let transaction: Transaction
    var showAccount = false

    private var detail: String {
        var parts = [Day.label(transaction.day)]
        if let quantity = transaction.quantity, quantity != 0, let price = transaction.price {
            parts.append("\(Format.quantity(abs(quantity))) × \(Format.money(price, cents: true))")
        }
        if showAccount, let account = transaction.account { parts.append(account) }
        return parts.joined(separator: " · ")
    }

    var body: some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                Text(transaction.name).lineLimit(1)
                Text(detail).font(.footnote).foregroundStyle(.secondary).lineLimit(1)
            }
            Spacer(minLength: 8)
            // Not red for a purchase: money moved, nothing was lost.
            Text((transaction.cash > 0 ? "+" : "") + Format.money(transaction.cash, cents: true))
                .monospacedDigit()
                .foregroundStyle(transaction.cash > 0 ? Theme.up : .primary)
                .layoutPriority(1)
        }
        .accessibilityElement(children: .combine)
    }
}
