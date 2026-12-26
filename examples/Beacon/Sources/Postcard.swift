import SwiftUI

/// A resolution-independent illustration, so the sample has no network or asset dependencies.
struct Postcard: View {
    var body: some View {
        Canvas { context, size in
            context.scaleBy(x: size.width / 350, y: size.height / 300)
            func color(_ hex: Int) -> Color {
                Color(red: Double(hex >> 16) / 255, green: Double((hex >> 8) & 255) / 255, blue: Double(hex & 255) / 255)
            }
            func shape(_ hex: Int, _ points: [(CGFloat, CGFloat)]) {
                var path = Path()
                path.addLines(points.map { CGPoint(x: $0.0, y: $0.1) })
                path.closeSubpath()
                context.fill(path, with: .color(color(hex)))
            }
            func bar(_ hex: Int, _ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat) {
                context.fill(Path(CGRect(x: x, y: y, width: w, height: h)), with: .color(color(hex)))
            }
            let card = Path(CGRect(x: 0, y: 0, width: 350, height: 300))
            context.fill(card, with: .linearGradient(Gradient(colors: [color(0x80c8dd), color(0xffdc9f)]),
                                                        startPoint: .zero, endPoint: CGPoint(x: 0, y: 170)))
            context.fill(Path(ellipseIn: CGRect(x: 48, y: 40, width: 86, height: 86)), with: .color(color(0xfff3c3)))
            shape(0x7cb0ad, [(0, 118), (27, 107), (60, 131), (99, 138), (126, 148), (0, 148)])
            shape(0x59848c, [(0, 137), (27, 130), (59, 138), (93, 150), (0, 150)])
            bar(0x408e9b, 0, 146, 350, 154)
            for n in 0..<36 {
                let x = CGFloat((n * 91) % 290)
                let y = CGFloat((n * 31) % 75 + 150)
                bar(n.isMultiple(of: 3) ? 0xe1d5a6 : 0x78b7af, x, y, CGFloat(10 + (n * 3) % 46), 1.4)
            }
            for (x, y) in [(155, 70), (179, 52), (187, 82)] {
                let p = CGFloat(x), q = CGFloat(y)
                shape(0x284656, [(p-10, q-4), (p, q), (p+9, q-5), (p, q+4)])
            }
            shape(0x233d47, [(70, 179), (98, 179), (93, 185), (75, 185)])
            shape(0xffefd0, [(85, 150), (85, 176), (69, 176)])
            shape(0xf08649, [(88, 154), (88, 176), (99, 176)])
            shape(0xe88848, [(213, 145), (230, 130), (260, 132), (283, 109), (350, 91), (350, 178), (202, 184)])
            shape(0x235569, [(350, 106), (318, 138), (282, 143), (251, 159), (236, 182), (191, 186), (141, 210), (103, 215), (0, 242), (0, 300), (350, 300)])
            shape(0x326d74, [(350, 113), (292, 146), (257, 173), (228, 177), (271, 183), (350, 150)])
            shape(0x143a4b, [(350, 147), (286, 175), (244, 186), (205, 214), (151, 210), (94, 225), (0, 235), (0, 300), (350, 300)])
            shape(0x61805d, [(127, 187), (170, 156), (222, 145), (260, 146), (224, 162), (168, 187)])
            shape(0x1c4750, [(121, 196), (173, 175), (244, 161), (224, 188), (196, 198)])
            shape(0xfdf0ce, [(219, 74), (237, 74), (247, 150), (208, 150)])
            shape(0xbad0c4, [(229, 75), (237, 75), (247, 150), (231, 150)])
            shape(0xda4623, [(217, 94), (240, 94), (242, 112), (214, 112)])
            bar(0x143a4b, 213, 71, 30, 6)
            bar(0x26455a, 218, 55, 20, 17)
            bar(0xffcd78, 221, 58, 7, 12)
            bar(0xffeab4, 230, 58, 5, 12)
            bar(0x143a4b, 227, 36, 2, 15)
            shape(0xcf4526, [(211, 56), (228, 42), (245, 56)])
            bar(0x26455a, 220, 131, 7, 19)
            bar(0xffebce, 249, 129, 34, 20)
            shape(0xb54423, [(244, 130), (259, 118), (276, 118), (289, 130)])
            bar(0x26455a, 255, 135, 6, 9)
            shape(0x102d3c, [(0, 242), (58, 206), (92, 224), (132, 215), (203, 234), (287, 195), (350, 181), (350, 300), (0, 300)])
        }.accessibilityHidden(true)
    }
}
