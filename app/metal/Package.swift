// swift-tools-version: 6.0
// babel-metal: Babel's fast speech engine. It keeps Cohere Transcribe 2 Nano loaded on the Mac's GPU with
// cohere-metal's hand-written Metal kernels (MIT, github.com/BradleyFarquharson/cohere-metal) and transcribes
// what Babel sends it. GitHub Actions builds it for each release (.github/workflows/metal-engine.yml); the
// revision below must match app/metal/REVISION, which also pins export.py (tests/static_checks.sh checks it).
import PackageDescription

let package = Package(
    name: "babel-metal",
    platforms: [.macOS("15.0")],
    dependencies: [
        .package(url: "https://github.com/BradleyFarquharson/cohere-metal",
                 revision: "03ee5b8c0597c8bd414875944ddacbac96985d58"),
    ],
    targets: [
        .executableTarget(
            name: "babel-metal",
            dependencies: [.product(name: "CohereMetal", package: "cohere-metal")]
        ),
    ],
    swiftLanguageModes: [.v5]
)
