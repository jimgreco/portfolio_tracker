import SwiftUI

/// The web app's palette (webapp/index.html), light and dark.
enum Theme {
    static let accent = color(0x1F6FCF, 0x62A8F5)
    static let up = color(0x0B6E2C, 0x5BCB7C)
    static let down = color(0xC93033, 0xF2797A)
    static let series: [Color] = [
        color(0x257DE0, 0x338CED), color(0xF47230, 0xE76624), color(0x00B894, 0x00A888), color(0xF2A600, 0xD28E05),
        color(0xEE7FAC, 0xE24D8B), color(0x008A17, 0x0AAC23), color(0x6A4CE2, 0x9887EF), color(0xEC4647, 0xEB6263)
    ]
    static let other = color(0x97A0B0, 0x6C778B)
    static let card = Color(uiColor: .secondarySystemGroupedBackground)
    static let page = Color(uiColor: .systemGroupedBackground)

    private static let classes = ["Stocks", "Funds", "Bonds", "Cash", "Crypto", "Options", "Real estate", "Private"]

    /// An asset class has the same color everywhere, as on the web.
    static func assetClass(_ name: String) -> Color {
        classes.firstIndex(of: name).map { series[$0] } ?? other
    }

    static func change(_ value: Double) -> Color { value > 0 ? up : value < 0 ? down : .secondary }

    private static func color(_ light: UInt32, _ dark: UInt32) -> Color {
        Color(uiColor: UIColor { traits in
            let hex = traits.userInterfaceStyle == .dark ? dark : light
            return UIColor(red: CGFloat(hex >> 16 & 255) / 255, green: CGFloat(hex >> 8 & 255) / 255,
                           blue: CGFloat(hex & 255) / 255, alpha: 1)
        })
    }
}

struct Card<Content: View>: View {
    var title: String?
    @ViewBuilder var content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let title { Text(title).font(.headline) }
            content
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(16)
        .background(Theme.card, in: .rect(cornerRadius: 20))
    }
}

/// ▲ $1,234 (+1.20%), in green or red.
struct Delta: View {
    let value: Double?
    var pct: Double?

    var body: some View {
        if let value {
            Text("\(value > 0 ? "▲ " : value < 0 ? "▼ " : "")\(Format.money(abs(value)))\(pct.map { " (\(Format.percent($0)))" } ?? "")")
                .foregroundStyle(Theme.change(value))
                .monospacedDigit()
                .accessibilityLabel("\(value < 0 ? "Down" : "Up") \(Format.money(abs(value)))\(pct.map { ", \(Format.percent(abs($0), signed: false))" } ?? "")")
        } else {
            Text("—").foregroundStyle(.secondary)
        }
    }
}

struct Tile: View {
    let label: String
    let value: String
    var color: Color = .primary
    var note: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(label).font(.footnote).foregroundStyle(.secondary)
            Text(value).font(.title3.weight(.semibold)).monospacedDigit().foregroundStyle(color)
                .lineLimit(1).minimumScaleFactor(0.6)
            if let note { Text(note).font(.caption).foregroundStyle(.secondary).lineLimit(2) }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .padding(14)
        .background(Theme.card, in: .rect(cornerRadius: 16))
        .accessibilityElement(children: .combine)
    }
}

struct Dot: View {
    let color: Color
    var body: some View { Circle().fill(color).frame(width: 9, height: 9).accessibilityHidden(true) }
}

/// Shows a screen's data, or why there is none. With data already up, a failed
/// refresh only adds a line at the top.
struct Loaded<T: Decodable, Content: View>: View {
    let query: Query<T>
    let retry: () async -> Void
    @ViewBuilder var content: (T) -> Content

    var body: some View {
        if let value = query.value {
            content(value).safeAreaInset(edge: .top, spacing: 0) {
                if let error = query.error {
                    Label("\(error) Showing the last figures.", systemImage: "wifi.slash")
                        .font(.footnote)
                        .padding(.horizontal, 14).padding(.vertical, 8)
                        .frame(maxWidth: .infinity)
                        .background(.regularMaterial)
                }
            }
        } else if let error = query.error {
            ContentUnavailableView {
                Label("Couldn't load", systemImage: "wifi.slash")
            } description: {
                Text(error)
            } actions: {
                Button("Try Again") { Task { await retry() } }.buttonStyle(.borderedProminent)
            }
        } else {
            ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }
}

/// A scrolling page of cards.
struct Page<Content: View>: View {
    @ViewBuilder var content: Content

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) { content }
                .padding(.horizontal, 16)
                .padding(.bottom, 24)
        }
        .background(Theme.page)
    }
}

extension View {
    /// Pull to refresh. The work is its own task because SwiftUI cancels the
    /// refresh action when the screen redraws, which loading causes.
    func refreshes(_ action: @escaping @MainActor () async -> Void) -> some View {
        refreshable { await Task { await action() }.value }
    }

    func errorAlert(_ message: Binding<String?>) -> some View {
        alert("That didn't work", isPresented: Binding(get: { message.wrappedValue != nil }, set: { if !$0 { message.wrappedValue = nil } })) {
            Button("OK", role: .cancel) {}
        } message: {
            Text(message.wrappedValue ?? "")
        }
    }
}
