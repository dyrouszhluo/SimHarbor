import Foundation
import MachO

/// Image, UUID and offset for addresses of the running process (used for non-fatal errors).
enum RuntimeFrames {
    static func frames(_ addresses: [NSNumber]) -> [[String: Any]] {
        let appRoot = ReportConverter.bundleRoot(Bundle.main.executablePath)
        return addresses.prefix(DiagLimits.frames).enumerated().map { index, number in
            // The first frame is symbolicated as-is by the host, so step back into the call.
            let address = number.uintValue &- (index == 0 ? 1 : 0)
            var info = Dl_info()
            guard let pointer = UnsafeRawPointer(bitPattern: address), dladdr(pointer, &info) != 0,
                  let base = info.dli_fbase, let name = info.dli_fname
            else {
                return ReportConverter.frameEntry(image: nil, uuid: nil, arch: nil, offset: nil,
                                                  symbol: nil, inApp: false)
            }
            let path = String(cString: name)
            let inApp = appRoot.map(path.hasPrefix) ?? false
            let header = base.assumingMemoryBound(to: mach_header_64.self)
            return ReportConverter.frameEntry(
                image: (path as NSString).lastPathComponent,
                uuid: uuid(header),
                arch: ReportConverter.arch(cpuType: Int(header.pointee.cputype), subtype: Int(header.pointee.cpusubtype)),
                offset: Int(address - UInt(bitPattern: base)),
                symbol: inApp ? nil : info.dli_sname.map { String(cString: $0) },
                inApp: inApp)
        }
    }

    private static func uuid(_ header: UnsafePointer<mach_header_64>) -> String? {
        var cursor = UnsafeRawPointer(header).advanced(by: MemoryLayout<mach_header_64>.size)
        for _ in 0..<header.pointee.ncmds {
            let command = cursor.load(as: load_command.self)
            if command.cmd == UInt32(LC_UUID) {
                return UUID(uuid: cursor.load(as: uuid_command.self).uuid).uuidString
            }
            cursor = cursor.advanced(by: Int(command.cmdsize))
        }
        return nil
    }
}
