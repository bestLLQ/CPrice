import Foundation
import Vision
import AppKit

for path in CommandLine.arguments.dropFirst() {
  guard let image = NSImage(contentsOfFile: path),
        let cgImage = image.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
    print("ERR\t\(path)")
    continue
  }
  let request = VNClassifyImageRequest()
  let handler = VNImageRequestHandler(cgImage: cgImage, options: [:])
  do {
    try handler.perform([request])
  } catch {
    print("ERR\t\(path)")
    continue
  }
  let fields = (request.results ?? []).prefix(50).flatMap {
    [$0.identifier, String(format: "%.6f", $0.confidence)]
  }
  print(([path] + fields).joined(separator: "\t"))
}
