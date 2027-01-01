# Third-party barcode decoder

- Upstream: [@zxing/library](https://github.com/zxing-js/library), version **0.23.0**; package: [npm](https://www.npmjs.com/package/@zxing/library/v/0.23.0).
- Vendored unchanged from the npm tarball path `package/umd/index.min.js` as `zxing-library-0.23.0.min.js`.
- SHA-256: `3ede94153fb0c5b67a12d7adff6decd827c2b22714fdc6faecf27a8f20937ea6`.
- License/attribution: see `zxing-library-LICENSE.txt` (upstream Apache-2.0 and bundled notices). The bundled dependency `ts-custom-error` is MIT; see `ts-custom-error-LICENSE.txt`.

The browser loads this bundled script from the same application origin only when
needed. No third-party CDN, server-side image decoding, or image upload is
required. To update, review a pinned package version and its complete license
notices, copy the published UMD asset and update the checksum regression test.
