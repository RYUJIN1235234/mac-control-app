import AppKit
import Foundation
import SwiftUI

enum ByteDisplayFormatter {
    static func string(fromBytes bytes: Int64?) -> String {
        guard let bytes, bytes >= 0 else { return "-" }
        let formatter = ByteCountFormatter()
        formatter.allowedUnits = [.useGB, .useTB, .useMB, .useKB]
        formatter.countStyle = .file
        formatter.includesUnit = true
        formatter.isAdaptive = true
        return formatter.string(fromByteCount: bytes)
    }

    static func percentString(_ percent: Double?) -> String {
        guard let percent else { return "-" }
        return String(format: "%.1f%%", min(max(percent, 0), 100))
    }

    static func integerPercentString(_ percent: Double?) -> String {
        guard let percent else { return "-" }
        let clamped = min(max(percent, 0), 100)
        return "\(Int(clamped.rounded()))%"
    }

    /// Formats RAM usage in binary GB (1024^3) like Activity Monitor, e.g. "10.4 / 16.0 GB".
    static func memoryRatioString(usedBytes: Int64, totalBytes: Int64) -> String {
        guard totalBytes > 0 else { return "-" }
        let gib = 1024.0 * 1024.0 * 1024.0
        let mib = 1024.0 * 1024.0
        let used = Double(max(usedBytes, 0))
        let total = Double(totalBytes)
        if total >= gib {
            return String(format: "%.1f / %.1f GB", used / gib, total / gib)
        }
        return String(format: "%.0f / %.0f MB", used / mib, total / mib)
    }

    /// Formats a single RAM byte count in binary GB (1024^3), e.g. "5.6 GB".
    static func memoryBytesString(_ bytes: Int64?) -> String {
        guard let bytes, bytes >= 0 else { return "-" }
        let gib = 1024.0 * 1024.0 * 1024.0
        let mib = 1024.0 * 1024.0
        let value = Double(bytes)
        if value >= gib {
            return String(format: "%.1f GB", value / gib)
        }
        return String(format: "%.0f MB", value / mib)
    }

    /// Formats disk volume usage in decimal GB/TB (1000^3) like Finder, e.g. "120 / 245 GB" or "1.2 / 2.0 TB".
    static func storageRatioString(usedBytes: Int64?, totalBytes: Int64?) -> String {
        guard let usedBytes, let totalBytes, totalBytes > 0 else { return "-" }
        let used = Double(max(usedBytes, 0))
        let total = Double(totalBytes)
        let tb = 1_000_000_000_000.0
        let gb = 1_000_000_000.0
        let mb = 1_000_000.0

        if total >= tb {
            return String(format: "%.1f / %.1f TB", used / tb, total / tb)
        }
        if total >= gb {
            let usedGB = used / gb
            let totalGB = total / gb
            return "\(compactStorageNumber(usedGB)) / \(compactStorageNumber(totalGB)) GB"
        }
        return String(format: "%.0f / %.0f MB", used / mb, total / mb)
    }

    private static func compactStorageNumber(_ value: Double) -> String {
        if value >= 10 || value == 0 {
            return String(format: "%.0f", value)
        }
        return String(format: "%.1f", value)
    }

    static func timeString(_ date: Date?) -> String {
        guard let date else { return "업데이트 대기 중" }
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "ko_KR")
        formatter.dateFormat = "HH:mm:ss"
        return formatter.string(from: date)
    }
}

struct StatusPillView: View {
    let connectionState: ConnectionState

    private var label: String {
        switch connectionState {
        case .online:
            return "온라인"
        case .connecting:
            return "연결 중"
        case .offline:
            return "오프라인"
        }
    }

    private var tint: Color {
        switch connectionState {
        case .online:
            return .green
        case .connecting:
            return .orange
        case .offline:
            return .red
        }
    }

    var body: some View {
        HStack(spacing: 5) {
            Circle()
                .fill(tint)
                .frame(width: 7, height: 7)
            Text(label)
                .font(.caption.weight(.medium))
                .foregroundColor(.primary)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 3)
        .background(tint.opacity(0.14), in: Capsule())
    }
}

struct FeedbackBannerView: View {
    let banner: FeedbackBanner
    let onDismiss: () -> Void

    private var iconName: String {
        switch banner.kind {
        case .success:
            return "checkmark.circle.fill"
        case .info:
            return "info.circle.fill"
        case .error:
            return "exclamationmark.triangle.fill"
        }
    }

    private var tint: Color {
        switch banner.kind {
        case .success:
            return .green
        case .info:
            return .blue
        case .error:
            return .red
        }
    }

    var body: some View {
        HStack(alignment: .top, spacing: 8) {
            Image(systemName: iconName)
                .foregroundColor(tint)
                .font(.callout)
                .padding(.top, 1)

            Text(banner.message)
                .font(.caption)
                .foregroundColor(.primary)
                .fixedSize(horizontal: false, vertical: true)

            Spacer(minLength: 4)

            Button(action: onDismiss) {
                Image(systemName: "xmark")
                    .font(.caption2.weight(.semibold))
                    .foregroundColor(.secondary)
            }
            .buttonStyle(.plain)
            .help("닫기")
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .background(tint.opacity(0.12), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .strokeBorder(tint.opacity(0.28), lineWidth: 1)
        )
    }
}

struct CapacityProgressBar: View {
    let usedPercent: Double
    var overrideColor: Color? = nil
    var height: CGFloat = 6

    private var clampedFraction: Double {
        min(max(usedPercent / 100.0, 0), 1)
    }

    private var barColor: Color {
        if let overrideColor {
            return overrideColor
        }
        if usedPercent >= 90 {
            return .red
        } else if usedPercent >= 75 {
            return .orange
        } else {
            return .accentColor
        }
    }

    var body: some View {
        GeometryReader { geo in
            ZStack(alignment: .leading) {
                Capsule()
                    .fill(Color.secondary.opacity(0.18))
                if clampedFraction > 0 {
                    Capsule()
                        .fill(barColor)
                        .frame(width: max(height * 0.75, geo.size.width * clampedFraction))
                }
            }
        }
        .frame(height: height)
    }
}

struct SectionHeaderRow: View {
    let title: String
    let countText: String?

    init(title: String, countText: String? = nil) {
        self.title = title
        self.countText = countText
    }

    var body: some View {
        HStack(spacing: 6) {
            Text(title)
                .font(.caption.weight(.semibold))
                .foregroundColor(.secondary)
            if let countText {
                Text(countText)
                    .font(.caption2.weight(.semibold))
                    .foregroundColor(.secondary)
                    .padding(.horizontal, 6)
                    .padding(.vertical, 1)
                    .background(Color.secondary.opacity(0.14), in: Capsule())
            }
            Spacer()
        }
    }
}

// MARK: - Shared Card / Badge / Sparkline Components

struct CardBackground: ViewModifier {
    var padding: CGFloat = 10

    func body(content: Content) -> some View {
        content
            .padding(padding)
            .background(Color.secondary.opacity(0.08), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
    }
}

extension View {
    func cardStyle(padding: CGFloat = 10) -> some View {
        modifier(CardBackground(padding: padding))
    }
}

struct TagBadge: View {
    let text: String
    var color: Color = .secondary

    var body: some View {
        Text(text)
            .font(.caption2.weight(.semibold))
            .foregroundColor(color)
            .padding(.horizontal, 6)
            .padding(.vertical, 1)
            .background(color.opacity(0.14), in: Capsule())
    }
}

/// Minimal sparkline drawn with Path (no Charts framework dependency for CLT builds).
struct SparklineView: View {
    let values: [Double]
    var maxValue: Double? = nil
    var color: Color = .accentColor

    var body: some View {
        GeometryReader { geo in
            let upper = max(maxValue ?? (values.max() ?? 1), 0.0001)
            let count = values.count
            if count >= 2 {
                let stepX = geo.size.width / CGFloat(count - 1)
                let points: [CGPoint] = values.enumerated().map { idx, value in
                    let ratio = min(max(value / upper, 0), 1)
                    return CGPoint(x: CGFloat(idx) * stepX, y: geo.size.height * (1 - CGFloat(ratio)))
                }
                ZStack {
                    Path { path in
                        path.move(to: CGPoint(x: points[0].x, y: geo.size.height))
                        for p in points { path.addLine(to: p) }
                        path.addLine(to: CGPoint(x: points[count - 1].x, y: geo.size.height))
                        path.closeSubpath()
                    }
                    .fill(color.opacity(0.15))
                    Path { path in
                        path.move(to: points[0])
                        for p in points.dropFirst() { path.addLine(to: p) }
                    }
                    .stroke(color, style: StrokeStyle(lineWidth: 1.5, lineCap: .round, lineJoin: .round))
                }
            } else {
                Rectangle()
                    .fill(Color.secondary.opacity(0.08))
                    .overlay(
                        Text("데이터 수집 중")
                            .font(.caption2)
                            .foregroundColor(.secondary)
                    )
            }
        }
    }
}

enum CPULoadStyle {
    static func style(_ percent: Double) -> (label: String, color: Color) {
        if percent >= 80 {
            return ("높음", .red)
        } else if percent >= 50 {
            return ("주의", .orange)
        } else {
            return ("정상", .green)
        }
    }
}

enum MemoryPressureStyle {
    static func style(_ level: String) -> (label: String, color: Color, barColor: Color, isCritical: Bool) {
        switch level.lowercased() {
        case "critical":
            return ("위험", .red, .red, true)
        case "warn", "warning":
            return ("주의", .orange, .orange, false)
        default:
            return ("정상", .green, .accentColor, false)
        }
    }
}

enum PathDisplay {
    static func abbreviateHome(_ path: String) -> String {
        let home = NSHomeDirectory()
        if path.hasPrefix(home) {
            return "~" + String(path.dropFirst(home.count))
        }
        return path
    }
}

/// Clickable row chrome used in the popover to jump into a detail window section.
struct DrillDownRow<Content: View>: View {
    let action: () -> Void
    @ViewBuilder let content: () -> Content
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 8) {
                content()
                Image(systemName: "chevron.right")
                    .font(.caption2.weight(.semibold))
                    .foregroundColor(.secondary)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 8)
            .contentShape(Rectangle())
            .background(
                Color.secondary.opacity(hovering ? 0.16 : 0.08),
                in: RoundedRectangle(cornerRadius: 8, style: .continuous)
            )
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
    }
}

/// Sparkline bound to `MetricHistoryModel` only, so history updates re-render just this view.
struct HistorySparklineView: View {
    enum Metric { case memory, load }

    @ObservedObject var history: MetricHistoryModel
    let metric: Metric
    /// For `.load`, the scale is max(cores, observed max); for `.memory` it is 100.
    var cores: Double = 1
    var color: Color = .accentColor

    var body: some View {
        switch metric {
        case .memory:
            SparklineView(values: history.memory, maxValue: 100, color: color)
        case .load:
            SparklineView(values: history.load, maxValue: max(cores, history.load.max() ?? 1), color: color)
        }
    }
}

/// Reports whether the hosting window is actually on screen (ordered in and not fully occluded).
/// Used for the MenuBarExtra panel, whose SwiftUI root may stay alive between openings.
struct WindowVisibilityReader: NSViewRepresentable {
    let onChange: (Bool) -> Void

    func makeNSView(context: Context) -> VisibilityTrackingView {
        let view = VisibilityTrackingView()
        view.onChange = onChange
        return view
    }

    func updateNSView(_ nsView: VisibilityTrackingView, context: Context) {
        nsView.onChange = onChange
    }

    final class VisibilityTrackingView: NSView {
        var onChange: ((Bool) -> Void)?
        private var observers: [NSObjectProtocol] = []
        private var lastReported: Bool?

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            removeObservers()
            guard let window else { return }
            let center = NotificationCenter.default
            let names: [Notification.Name] = [
                NSWindow.didChangeOcclusionStateNotification,
                NSWindow.didBecomeKeyNotification,
                NSWindow.willCloseNotification,
            ]
            for name in names {
                observers.append(center.addObserver(forName: name, object: window, queue: .main) { [weak self] note in
                    MainActor.assumeIsolated {
                        switch note.name {
                        case NSWindow.willCloseNotification:
                            self?.report(forced: false)
                        case NSWindow.didBecomeKeyNotification:
                            // A key panel is on screen even if occlusion state has not caught up yet.
                            self?.report(forced: true)
                        default:
                            self?.report(forced: nil)
                        }
                    }
                })
            }
            // Initial attach happens before the panel is ordered in: only report if already visible,
            // never an initial "hidden" (which could race with onAppear and blank the popover).
            if window.isVisible && window.occlusionState.contains(.visible) {
                report(forced: true)
            }
        }

        /// `forced`: true/false overrides the computed state; nil derives it from the window.
        private func report(forced: Bool?) {
            guard let window else { return }
            let visible = forced ?? (window.isVisible && window.occlusionState.contains(.visible))
            guard visible != lastReported else { return }
            lastReported = visible
            // Defer so SwiftUI state is never mutated during a view update pass.
            DispatchQueue.main.async { [weak self] in
                self?.onChange?(visible)
            }
        }

        private func removeObservers() {
            observers.forEach { NotificationCenter.default.removeObserver($0) }
            observers.removeAll()
        }

        deinit {
            observers.forEach { NotificationCenter.default.removeObserver($0) }
        }
    }
}
