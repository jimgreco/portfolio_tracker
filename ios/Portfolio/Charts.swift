import Charts
import SwiftUI

struct RangePicker: View {
    @Binding var range: HistoryRange

    var body: some View {
        Picker("Range", selection: $range) {
            ForEach(HistoryRange.allCases) { Text($0.label).tag($0) }
        }
        .pickerStyle(.segmented)
    }
}

/// A figure over a line chart. Touch and hold, or drag, to read any day.
struct HistoryChart: View {
    let title: String
    let points: [ChartPoint]
    /// The change over the range. The server's figure where there is one: it
    /// leaves out accounts added or closed. Otherwise last minus first.
    var change: Change?
    var color: Color = Theme.series[0]
    var height: CGFloat = 200
    @State private var selected: Date?

    private var shown: ChartPoint? {
        guard let selected else { return points.last }
        return points.min { abs($0.date.timeIntervalSince(selected)) < abs($1.date.timeIntervalSince(selected)) }
    }

    private var rangeChange: Change? {
        if let change { return change }
        guard let first = points.first?.value, let last = points.last?.value, points.count > 1 else { return nil }
        return Change(change: last - first, pct: first == 0 ? nil : (last - first) / abs(first) * 100)
    }

    /// Fitted to the data so that small moves show, as in Stocks.
    private var domain: ClosedRange<Double> {
        let values = points.map(\.value)
        let low = values.min() ?? 0, high = values.max() ?? 1
        let pad = max((high - low) * 0.08, max(abs(high) * 0.002, 1))
        return (low - pad)...(high + pad)
    }

    var body: some View {
        let drawn = ChartPoint.thinned(points)
        let domain = domain
        VStack(alignment: .leading, spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                Text(selected == nil ? title : shown.map { $0.date.formatted(.dateTime.month(.abbreviated).day().year()) } ?? title)
                    .font(.subheadline).foregroundStyle(.secondary)
                Text(Format.money(shown?.value))
                    .font(.system(size: 36, weight: .bold, design: .rounded))
                    .monospacedDigit().lineLimit(1).minimumScaleFactor(0.5)
                Delta(value: rangeChange?.change, pct: rangeChange?.pct)
                    .font(.subheadline.weight(.medium))
                    .opacity(selected == nil ? 1 : 0)
            }
            Chart {
                ForEach(drawn) { point in
                    AreaMark(x: .value("Day", point.date), yStart: .value("Low", domain.lowerBound), yEnd: .value("Value", point.value))
                        .foregroundStyle(LinearGradient(colors: [color.opacity(0.28), color.opacity(0.02)], startPoint: .top, endPoint: .bottom))
                    LineMark(x: .value("Day", point.date), y: .value("Value", point.value))
                        .foregroundStyle(color)
                        .lineStyle(StrokeStyle(lineWidth: 2, lineCap: .round, lineJoin: .round))
                }
                if selected != nil, let shown {
                    RuleMark(x: .value("Day", shown.date)).foregroundStyle(.secondary).lineStyle(StrokeStyle(lineWidth: 1))
                    PointMark(x: .value("Day", shown.date), y: .value("Value", shown.value)).foregroundStyle(color)
                }
            }
            .chartYScale(domain: domain)
            .chartXSelection(value: $selected)
            .moneyAxis()
            .dateAxis(points)
            .frame(height: height)
            .sensoryFeedback(.selection, trigger: selected == nil ? nil : shown?.date)
            .accessibilityLabel("\(title) over time")
        }
    }
}

/// Values split into groups and stacked.
struct StackedChart: View {
    struct Group: Identifiable {
        let name: String
        let color: Color
        let points: [ChartPoint]
        var id: String { name }
    }

    let groups: [Group]
    var height: CGFloat = 220

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Chart {
                ForEach(groups) { group in
                    ForEach(ChartPoint.thinned(group.points, limit: 110)) { point in
                        AreaMark(x: .value("Day", point.date), y: .value("Value", point.value), stacking: .standard)
                            .foregroundStyle(by: .value("Group", group.name))
                    }
                }
            }
            .chartForegroundStyleScale(domain: groups.map(\.name), range: groups.map(\.color))
            .chartLegend(.hidden)
            .moneyAxis()
            .dateAxis(groups.first?.points ?? [])
            .frame(height: height)
            Legend(items: groups.map { ($0.name, $0.color, $0.points.last?.value) })
        }
    }

    /// Past eight groups the smallest fold into "Other", so colors never repeat.
    static func groups(days: [Date], series: [NetWorthHistory.Series], color: (Int, String) -> Color) -> [Group] {
        var rows = series.map { ($0.name, $0.values) }
        if rows.count > 8 {
            let rest = rows[7...].map(\.1)
            let sum = days.indices.map { day in rest.reduce(0) { $0 + ($1.indices.contains(day) ? $1[day] : 0) } }
            rows = Array(rows[..<7]) + [("Other (\(rest.count))", sum)]
        }
        // Two accounts may share a name, and a chart needs distinct ones.
        var seen: [String: Int] = [:]
        return rows.enumerated().map { index, row in
            seen[row.0, default: 0] += 1
            let count = seen[row.0] ?? 1
            return Group(name: count > 1 ? "\(row.0) (\(count))" : row.0,
                         color: row.0.hasPrefix("Other (") ? Theme.other : color(index, row.0),
                         points: zip(days, row.1).map { ChartPoint(date: $0, value: $1) })
        }
    }
}

struct Legend: View {
    let items: [(name: String, color: Color, value: Double?)]

    var body: some View {
        VStack(spacing: 8) {
            ForEach(items.indices, id: \.self) { index in
                let item = items[index]
                HStack(spacing: 8) {
                    Dot(color: item.color)
                    Text(item.name).lineLimit(1)
                    Spacer()
                    if let value = item.value { Text(Format.money(value)).monospacedDigit().foregroundStyle(.secondary) }
                }
                .font(.footnote)
                .accessibilityElement(children: .combine)
            }
        }
    }
}

struct Sparkline: View {
    let values: [Double]
    var color: Color

    var body: some View {
        GeometryReader { geometry in
            let low = values.min() ?? 0, span = max((values.max() ?? 0) - low, 0.01)
            let size = geometry.size
            Path { path in
                guard values.count > 1 else { return }
                for (index, value) in values.enumerated() {
                    let point = CGPoint(x: size.width * CGFloat(index) / CGFloat(values.count - 1),
                                        y: size.height * (1 - CGFloat((value - low) / span)))
                    if index == 0 { path.move(to: point) } else { path.addLine(to: point) }
                }
            }
            .stroke(color, style: StrokeStyle(lineWidth: 1.5, lineCap: .round, lineJoin: .round))
        }
        .accessibilityHidden(true)
    }
}

/// One bar split by share, and a row for each part.
struct AllocationView: View {
    let parts: [(name: String, value: Double, color: Color)]

    var body: some View {
        let total = parts.reduce(0) { $0 + $1.value }
        VStack(spacing: 14) {
            GeometryReader { geometry in
                let width = max(geometry.size.width - CGFloat(max(parts.count - 1, 0)) * 2, 0)
                HStack(spacing: 2) {
                    ForEach(parts.indices, id: \.self) { index in
                        Rectangle().fill(parts[index].color)
                            .frame(width: total > 0 ? width * parts[index].value / total : 0)
                    }
                }
            }
            .frame(height: 14)
            .clipShape(.capsule)
            .accessibilityHidden(true)
            ForEach(parts.indices, id: \.self) { index in
                let part = parts[index]
                HStack(spacing: 8) {
                    Dot(color: part.color)
                    Text(part.name).lineLimit(1)
                    Spacer()
                    Text(Format.money(part.value)).monospacedDigit()
                    Text(Format.percent(total > 0 ? part.value / total * 100 : nil, places: 1, signed: false))
                        .foregroundStyle(.secondary).monospacedDigit()
                        .frame(minWidth: 52, alignment: .trailing)
                }
                .font(.subheadline)
                .accessibilityElement(children: .combine)
            }
        }
    }
}

extension View {
    func moneyAxis() -> some View {
        chartYAxis {
            AxisMarks(position: .trailing, values: .automatic(desiredCount: 4)) { mark in
                AxisGridLine().foregroundStyle(.quaternary)
                AxisValueLabel {
                    if let value = mark.as(Double.self) { Text(Format.compact(value, exact: true)) }
                }
            }
        }
    }

    func dateAxis(_ points: [ChartPoint]) -> some View {
        let axis = DateTicks(from: points.first?.date, to: points.last?.date)
        return chartXAxis {
            AxisMarks(values: axis.dates) { _ in
                AxisGridLine().foregroundStyle(.quaternary)
                AxisValueLabel(format: axis.format)
            }
        }
    }
}
