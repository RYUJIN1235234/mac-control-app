import Foundation
import IOKit

/// SF Symbol matching the Mac this app runs on (MacBook, Mac mini, iMac, Mac Studio, Mac Pro),
/// so the menu bar icon fits every Mac instead of assuming one model.
enum MacHardwareSymbol {
    struct Symbols: Equatable {
        /// Shown while connected.
        let online: String
        /// Shown while connecting (outline variant when one exists).
        let connecting: String
    }

    static let current: Symbols = symbols(forProductName: productName())

    static func symbols(forProductName raw: String?) -> Symbols {
        let name = (raw ?? "").lowercased().replacingOccurrences(of: " ", with: "")
        if name.contains("macmini") { return Symbols(online: "macmini.fill", connecting: "macmini") }
        if name.contains("macstudio") { return Symbols(online: "macstudio.fill", connecting: "macstudio") }
        if name.contains("macpro") { return Symbols(online: "macpro.gen3.fill", connecting: "macpro.gen3") }
        if name.contains("macbook") { return Symbols(online: "laptopcomputer", connecting: "laptopcomputer") }
        if name.contains("imac") { return Symbols(online: "desktopcomputer", connecting: "desktopcomputer") }
        return Symbols(online: "desktopcomputer", connecting: "desktopcomputer")
    }

    /// Marketing name from the IORegistry ("MacBook Air (M2, 2022)", "Mac mini (2024)", ...),
    /// falling back to the model identifier ("Macmini9,1", "MacBookPro18,3") on older Macs.
    private static func productName() -> String? {
        let service = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("IOPlatformExpertDevice"))
        guard service != 0 else { return nil }
        defer { IOObjectRelease(service) }
        for key in ["product-name", "model"] {
            guard let value = IORegistryEntryCreateCFProperty(service, key as CFString, kCFAllocatorDefault, 0)?
                .takeRetainedValue()
            else { continue }
            if let data = value as? Data,
               let text = String(data: data.prefix { $0 != 0 }, encoding: .utf8), !text.isEmpty {
                return text
            }
            if let text = value as? String, !text.isEmpty { return text }
        }
        return nil
    }
}
