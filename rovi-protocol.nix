# The rovi-protocol Python binding (ADR-0017), built from the repo's Rust crate.
# Used by shell.nix and by hosts that run the web relay (apps/relay) from a pinned checkout.
{
  lib,
  buildPythonPackage,
  rustPlatform,
}:

buildPythonPackage {
  pname = "rovi-protocol";
  version = "0.1.0";
  pyproject = true;
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./crates/rovi-protocol/Cargo.toml
      ./crates/rovi-protocol/src
      ./bindings/python/Cargo.toml
      ./bindings/python/Cargo.lock
      ./bindings/python/pyproject.toml
      ./bindings/python/src
    ];
  };
  cargoRoot = "bindings/python";
  buildAndTestSubdir = "bindings/python";
  cargoDeps = rustPlatform.importCargoLock {
    lockFile = ./bindings/python/Cargo.lock;
  };
  nativeBuildInputs = [
    rustPlatform.cargoSetupHook
    rustPlatform.maturinBuildHook
  ];
  pythonImportsCheck = [ "rovi_protocol" ];
}
