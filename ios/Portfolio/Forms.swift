import SwiftUI

/// A form in a sheet, with Cancel and Save. It stays open, with what was typed,
/// if the save fails.
struct FormSheet<Content: View>: View {
    let title: String
    var canSave = true
    let save: () async throws -> Void
    @ViewBuilder var content: Content
    @Environment(\.dismiss) private var dismiss
    @State private var saving = false
    @State private var error: String?

    var body: some View {
        NavigationStack {
            Form { content }
                .disabled(saving)
                .navigationTitle(title)
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                    ToolbarItem(placement: .confirmationAction) {
                        Button("Save") { Task { await submit() } }.disabled(!canSave || saving)
                    }
                }
                .errorAlert($error)
        }
        .interactiveDismissDisabled(saving)
    }

    private func submit() async {
        saving = true
        defer { saving = false }
        do {
            try await save()
            dismiss()
        } catch {
            self.error = error.localizedDescription
        }
    }
}

struct NumberField: View {
    let label: String
    var prompt = "Optional"
    @Binding var text: String

    var body: some View {
        LabeledContent(label) {
            TextField(label, text: $text, prompt: Text(prompt))
                .keyboardType(.decimalPad)
                .multilineTextAlignment(.trailing)
        }
    }

    /// Blank is fine in an optional field; anything else must be a number.
    static func isValid(_ text: String) -> Bool { text.trimmed.isEmpty || Format.number(text) != nil }
}

extension String {
    var trimmed: String { trimmingCharacters(in: .whitespacesAndNewlines) }
    var nilIfBlank: String? { trimmed.isEmpty ? nil : trimmed }
}

/// Adds an account by hand, or edits any account.
struct AccountForm: View {
    var account: Account?
    @Environment(Session.self) private var session
    @State private var me = Query<Me>()
    @State private var name = ""
    @State private var institution = ""
    @State private var owner = ""
    @State private var custodian = ""
    @State private var category = "Taxable"
    @State private var kind = "asset"
    @State private var value = ""
    @State private var day = Date()
    @State private var notes = ""
    @State private var included = true
    @State private var ticker = ""
    @State private var fromDate = false
    @State private var trackDate = Date()

    init(account: Account? = nil) {
        self.account = account
        guard let account else { return }
        _name = State(initialValue: account.name)
        _institution = State(initialValue: account.institution)
        _owner = State(initialValue: account.owner ?? "")
        _custodian = State(initialValue: account.custodian ?? "")
        _category = State(initialValue: account.category)
        _kind = State(initialValue: account.kind)
        _notes = State(initialValue: account.notes)
        _included = State(initialValue: account.included)
        _ticker = State(initialValue: account.trackTicker ?? "")
        _fromDate = State(initialValue: account.trackRefDate != nil)
        _trackDate = State(initialValue: account.trackRefDate.flatMap(Day.date) ?? Date())
    }

    private var categories: [String] {
        let known = me.value?.categories ?? []
        return known.contains(category) ? known : [category] + known
    }

    var body: some View {
        FormSheet(title: account == nil ? "New Account" : "Edit Account",
                  canSave: name.nilIfBlank != nil && NumberField.isValid(value), save: save) {
            Section {
                TextField("Name", text: $name)
                TextField("Owner (optional)", text: $owner)
                TextField("Custodian (optional)", text: $custodian)
                if account?.isManual != false { TextField("Institution (optional)", text: $institution) }
                Picker("Type", selection: $category) { ForEach(categories, id: \.self) { Text($0) } }
                Picker("Counts as", selection: $kind) {
                    Text("Asset").tag("asset")
                    Text("Liability").tag("liability")
                }
            }
            if account == nil {
                Section {
                    NumberField(label: "Current value", text: $value)
                    DatePicker("As of", selection: $day, in: ...Date(), displayedComponents: .date)
                } footer: {
                    Text("Leave the value blank to add holdings instead.")
                }
            } else {
                Section { Toggle("Include in net worth", isOn: $included) }
            }
            if let account, account.isManual {
                Section {
                    TextField("Ticker to follow, such as SPY (optional)", text: $ticker)
                        .textInputAutocapitalization(.characters).autocorrectionDisabled()
                    if ticker.nilIfBlank != nil {
                        Toggle("Follow from a set date", isOn: $fromDate)
                        if fromDate { DatePicker("Date", selection: $trackDate, in: ...Date(), displayedComponents: .date) }
                    }
                } footer: {
                    Text("The latest recorded value then moves each day with the ticker, dividends included.")
                }
            }
            Section("Notes") { TextField("Notes", text: $notes, axis: .vertical).lineLimit(3...8) }
        }
        .task { await me.load(session, "/api/me") }
    }

    private func save() async throws {
        var body: [String: Any?] = ["name": name.trimmed, "owner": owner.trimmed, "custodian": custodian.trimmed, "category": category, "kind": kind, "notes": notes]
        if let account {
            body["included"] = included
            if account.isManual {
                body["institution"] = institution.trimmed
                let newTicker = ticker.trimmed.uppercased()
                let newDate = newTicker.isEmpty || !fromDate ? nil : Day.iso(trackDate)
                // Only when changed: the server checks tracking against live prices.
                if newTicker != (account.trackTicker ?? "") || newDate != account.trackRefDate {
                    body.updateValue(newTicker, forKey: "track_ticker")
                    body.updateValue(newDate, forKey: "track_ref_date")
                }
            }
            try await session.change("PATCH", "/api/accounts/\(account.id)", body)
        } else {
            body["institution"] = institution.trimmed
            if let amount = Format.number(value) {
                body["value"] = amount
                body["value_day"] = Day.iso(day)
            }
            try await session.change("POST", "/api/accounts", body)
        }
    }
}

struct ValueForm: View {
    let accountId: Int
    @Environment(Session.self) private var session
    @State private var value = ""
    @State private var day = Date()

    var body: some View {
        FormSheet(title: "Record a Value", canSave: Format.number(value) != nil, save: {
            try await session.change("POST", "/api/accounts/\(accountId)/values", ["day": Day.iso(day), "value": Format.number(value)])
        }) {
            Section {
                NumberField(label: "Value", prompt: "$0", text: $value)
                DatePicker("As of", selection: $day, in: ...Date(), displayedComponents: .date)
            } footer: {
                Text("A value carries forward until the next one. Past dates fill in history from old statements.")
            }
        }
        .presentationDetents([.medium, .large])
    }
}

struct HoldingForm: View {
    let accountId: Int
    var holding: AccountDetail.Holding?
    @Environment(Session.self) private var session
    @Environment(\.dismiss) private var dismiss
    @State private var me = Query<Me>()
    @State private var ticker = ""
    @State private var name = ""
    @State private var assetClass = "Stocks"
    @State private var brand = ""
    @State private var reference = ""
    @State private var quantity = ""
    @State private var price = ""
    @State private var value = ""
    @State private var cost = ""
    @State private var confirmRemove = false
    @State private var error: String?

    init(accountId: Int, holding: AccountDetail.Holding? = nil) {
        self.accountId = accountId
        self.holding = holding
        guard let holding else { return }
        _ticker = State(initialValue: holding.ticker ?? "")
        _name = State(initialValue: holding.name)
        _assetClass = State(initialValue: holding.assetClass)
        _brand = State(initialValue: holding.brand ?? "")
        _reference = State(initialValue: holding.reference ?? "")
        _quantity = State(initialValue: Format.editable(holding.quantity))
        _price = State(initialValue: Format.editable(holding.price))
        _cost = State(initialValue: Format.editable(holding.costBasis))
    }

    private var classes: [String] {
        let known = me.value?.assetClasses ?? []
        return known.contains(assetClass) ? known : [assetClass] + known
    }

    var body: some View {
        FormSheet(title: holding == nil ? "New Holding" : "Edit Holding",
                  canSave: [quantity, price, value, cost].allSatisfy(NumberField.isValid)
                      && (ticker.nilIfBlank ?? name.nilIfBlank ?? reference.nilIfBlank) != nil, save: save) {
            Section {
                TextField("Ticker (optional)", text: $ticker).textInputAutocapitalization(.characters).autocorrectionDisabled()
                TextField("Name", text: $name)
                Picker("Asset class", selection: $assetClass) { ForEach(classes, id: \.self) { Text($0) } }
            }
            Section {
                NumberField(label: "Quantity", text: $quantity)
                NumberField(label: "Price", prompt: "Latest close", text: $price)
                NumberField(label: "Or total value", text: $value)
                NumberField(label: "Cost basis", text: $cost)
            } footer: {
                Text("A ticker that a linked account also holds follows that account's daily close.")
            }
            Section("Watch") {
                TextField("Brand", text: $brand)
                TextField("Reference number", text: $reference).textInputAutocapitalization(.characters).autocorrectionDisabled()
            }
            if holding != nil {
                Section { Button("Remove Holding", role: .destructive) { confirmRemove = true } }
            }
        }
        .confirmationDialog("Remove this holding?", isPresented: $confirmRemove, titleVisibility: .visible) {
            Button("Remove", role: .destructive) { Task { await remove() } }
        }
        .errorAlert($error)
        .task { await me.load(session, "/api/me") }
    }

    private func save() async throws {
        let total = Format.number(value)
        let body: [String: Any?] = [
            "ticker": ticker.nilIfBlank, "name": name.trimmed, "asset_class": assetClass,
            "brand": brand.nilIfBlank, "reference": reference.nilIfBlank,
            "quantity": Format.number(quantity),
            // The server uses quantity × price when it has both, so a typed total must replace the price.
            "price": total == nil ? Format.number(price) : nil,
            "value": total, "cost_basis": Format.number(cost)
        ]
        if let holding {
            try await session.change("PUT", "/api/accounts/\(accountId)/holdings/\(holding.securityId)", body)
        } else {
            try await session.change("POST", "/api/accounts/\(accountId)/holdings", body)
        }
    }

    private func remove() async {
        guard let holding else { return }
        do {
            try await session.change("DELETE", "/api/accounts/\(accountId)/holdings/\(holding.securityId)")
            dismiss()
        } catch {
            self.error = error.localizedDescription
        }
    }
}

struct TransactionForm: View {
    let accounts: [Account]
    @Environment(Session.self) private var session
    @State private var accountId: Int?
    @State private var kind = Kind.deposit
    @State private var day = Date()
    @State private var name = ""
    @State private var amount = ""

    /// The server's type and subtype, and whether the cash leaves the account.
    enum Kind: String, CaseIterable {
        case deposit, withdrawal, dividend, interest, buy, sell, fee

        var type: String {
            switch self {
            case .buy, .sell, .fee: rawValue
            default: "cash"
            }
        }
        var subtype: String { self == .fee ? "account fee" : rawValue }
        var cashOut: Bool { self == .withdrawal || self == .buy || self == .fee }
    }

    var body: some View {
        FormSheet(title: "New Entry", canSave: accountId != nil && name.nilIfBlank != nil && Format.number(amount) != nil, save: save) {
            Picker("Account", selection: $accountId) {
                Text("Choose").tag(Int?.none)
                ForEach(accounts.filter { $0.closedOn == nil }.sorted(by: Account.inOrder)) { Text($0.label).tag(Int?.some($0.id)) }
            }
            Picker("Type", selection: $kind) { ForEach(Kind.allCases, id: \.self) { Text($0.rawValue.capitalized) } }
            DatePicker("Date", selection: $day, in: ...Date(), displayedComponents: .date)
            TextField("Description", text: $name)
            NumberField(label: "Amount", prompt: "$0", text: $amount)
        }
    }

    private func save() async throws {
        let size = abs(Format.number(amount) ?? 0)
        try await session.change("POST", "/api/activity", [
            "account_id": accountId, "day": Day.iso(day), "name": name.trimmed, "type": kind.type, "subtype": kind.subtype,
            "amount": kind.cashOut ? size : -size
        ])
    }
}
