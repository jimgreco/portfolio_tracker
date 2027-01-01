import SwiftUI

struct AccountsView: View {
    @Environment(Session.self) private var session
    @State private var accounts = Query<AccountList>()
    @State private var span = Span.day
    @State private var adding = false
    /// Accounts left out of net worth stay off the list until asked for.
    @State private var showingHidden = false

    enum Span: String, CaseIterable { case day = "1 day", month = "30 days", gain = "Unrealized gain" }

    var body: some View {
        Loaded(query: accounts, retry: load) { list in
            let shown = showingHidden ? list.accounts : list.accounts.filter(\.included)
            let open = shown.filter { $0.closedOn == nil }
            let closed = shown.filter { $0.closedOn != nil }.sorted(by: Account.inOrder)
            if list.accounts.isEmpty {
                ContentUnavailableView {
                    Label("No accounts", systemImage: "building.columns")
                } description: {
                    Text("Add one by hand here, or link a bank or brokerage on the website.")
                } actions: {
                    Button("Add Account") { adding = true }.buttonStyle(.borderedProminent)
                }
            } else {
                List {
                    Section {
                        LabeledContent {
                            Text(Format.money(total(open.filter(\.included)))).font(.headline).monospacedDigit().foregroundStyle(.primary)
                        } label: {
                            Text("Net of \(open.filter(\.included).count) accounts")
                        }
                    }
                    ForEach(categories(open), id: \.name) { category in
                        Section {
                            ForEach(category.accounts) { account in
                                NavigationLink(value: Route.account(account.id)) { AccountRow(account: account, span: span) }
                            }
                        } header: {
                            HStack {
                                Text(category.name)
                                Spacer()
                                Text(Format.money(total(category.accounts))).monospacedDigit()
                            }
                        }
                    }
                    if !closed.isEmpty {
                        Section {
                            DisclosureGroup("Closed (\(closed.count))") {
                                ForEach(closed) { account in
                                    NavigationLink(value: Route.account(account.id)) {
                                        VStack(alignment: .leading) {
                                            Text(account.label)
                                            Text("Closed \(Day.label(account.closedOn))").font(.footnote).foregroundStyle(.secondary)
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
        .navigationTitle("Accounts")
        .toolbar {
            if hiddenCount > 0 {
                ToolbarItem(placement: .topBarTrailing) {
                    Button(showingHidden ? "Hide Hidden Accounts" : "Show \(hiddenCount) Hidden",
                           systemImage: showingHidden ? "eye.slash" : "eye") { showingHidden.toggle() }
                }
            }
            ToolbarItem(placement: .topBarTrailing) {
                Menu("Change shown", systemImage: "calendar") {
                    Picker("Change shown", selection: $span) {
                        ForEach(Span.allCases, id: \.self) { Text($0.rawValue).tag($0) }
                    }
                }
            }
            ToolbarItem(placement: .topBarTrailing) {
                Button("Add Account", systemImage: "plus") { adding = true }
            }
        }
        .sheet(isPresented: $adding) { AccountForm() }
        .task(id: session.dataVersion) { await load() }
        .refreshes(load)
    }

    private var hiddenCount: Int { accounts.value?.accounts.filter { !$0.included }.count ?? 0 }

    private func load() async { await accounts.load(session, "/api/accounts") }

    private func total(_ accounts: [Account]) -> Double { accounts.reduce(0) { $0 + $1.signedValue } }

    private func categories(_ accounts: [Account]) -> [(name: String, accounts: [Account])] {
        Dictionary(grouping: accounts, by: \.category)
            .map { (name: $0.key, accounts: $0.value.sorted(by: Account.inOrder)) }
            .sorted { $0.name.compare($1.name, options: [.caseInsensitive, .diacriticInsensitive, .numeric]) == .orderedAscending }
    }
}

struct AccountRow: View {
    let account: Account
    let span: AccountsView.Span

    private var change: Double? {
        switch span {
        case .day: account.change1D.map { $0 * account.sign }
        case .month: account.change1M.map { $0 * account.sign }
        case .gain: account.gain
        }
    }

    private var detail: String {
        if account.itemStatus.map({ $0 != "ok" }) == true { return "Needs reconnecting" }
        if let tracking = account.tracking, tracking.value != nil { return "Follows \(tracking.ticker)" }
        if account.isManual, let day = account.valueDay { return "\(account.institutionName) · \(Day.short(day))" }
        return [account.institutionName, account.mask.map { "••\($0)" }].compactMap { $0 }.joined(separator: " ")
    }

    var body: some View {
        HStack(spacing: 8) {
            VStack(alignment: .leading, spacing: 2) {
                Text(account.label).lineLimit(1).minimumScaleFactor(0.85)
                Text(account.included ? detail : "Not in net worth · \(detail)")
                    .font(.footnote).foregroundStyle(.secondary).lineLimit(1)
            }
            Spacer(minLength: 0)
            if let spark = account.spark, Set(spark).count > 1 {
                // A falling debt is good news.
                let rise = ((spark.last ?? 0) - (spark.first ?? 0)) * account.sign
                Sparkline(values: spark, color: Theme.change(rise)).frame(width: 40, height: 24)
            }
            VStack(alignment: .trailing, spacing: 2) {
                Text(Format.money(account.currentValue.map { $0 * account.sign })).monospacedDigit()
                Delta(value: change).font(.footnote)
            }
            .layoutPriority(1)
        }
        .accessibilityElement(children: .combine)
    }
}
