{
  pkgs ? import <nixpkgs> { },
}:

let
  roviProtocol = pkgs.python3Packages.callPackage ./rovi-protocol.nix { };
in
pkgs.mkShell {
  packages = [
    pkgs.espflash
    pkgs.espup
    pkgs.ffmpeg
    pkgs.go-task
    pkgs.iw
    pkgs.probe-rs-tools
    (pkgs.python3.withPackages (p: [
      p.aiohttp
      p.aiortc
      p.bleak
      p.matplotlib
      p.opencv4
      roviProtocol
    ]))
    pkgs.rustup
    pkgs.v4l-utils
    pkgs.wasm-bindgen-cli # the phone protocol module; version pinned in bindings/wasm/Cargo.toml
  ];

}
