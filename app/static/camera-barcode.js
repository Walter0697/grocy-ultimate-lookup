(() => {
  "use strict";

  // Product codes only. Do not interpret camera data as links or commands.
  const NATIVE_FORMATS = ["ean_13", "ean_8", "upc_a", "upc_e", "code_128", "code_39", "code_93", "itf", "codabar"];
  const ZXING_FORMATS = ["EAN_13", "EAN_8", "UPC_A", "UPC_E", "CODE_128", "CODE_39", "CODE_93", "ITF", "CODABAR"];
  const FALLBACK_URL = "/static/vendor/zxing-library-0.23.0.min.js";
  const FRAME_INTERVAL = 160;
  let libraryPromise;
  function loadFallbackLibrary() {
    if (window.ZXing?.MultiFormatReader) return Promise.resolve(window.ZXing);
    if (!libraryPromise) {
      libraryPromise = new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = FALLBACK_URL;
        script.async = true;
        script.onload = () => window.ZXing?.MultiFormatReader
          ? resolve(window.ZXing)
          : reject(new Error("Local barcode decoder was not loaded."));
        script.onerror = () => {
          script.remove();
          reject(new Error("Local barcode decoder could not load."));
        };
        document.head.append(script);
      }).catch(error => {
        libraryPromise = undefined;
        throw error;
      });
    }
    return libraryPromise;
  }

  function cleanCode(value) {
    if (typeof value !== "string") return null;
    const code = value.trim();
    return code.length > 0 && code.length <= 128 && /^[\x20-\x7e]+$/.test(code) ? code : null;
  }

  async function createFallbackDecoder() {
    const zxing = await loadFallbackLibrary();
    const reader = new zxing.MultiFormatReader();
    const hints = new Map();
    hints.set(zxing.DecodeHintType.POSSIBLE_FORMATS, ZXING_FORMATS.map(name => zxing.BarcodeFormat[name]));
    hints.set(zxing.DecodeHintType.TRY_HARDER, true);
    reader.setHints(hints);
    const canvas = document.createElement("canvas");
    const context = canvas.getContext("2d", { willReadFrequently: true });
    if (!context) throw new Error("Camera image decoding is unavailable.");
    return {
      decode(video) {
        // Bound per-frame work and never retain, upload or serialize frames.
        const scale = Math.min(1, 960 / Math.max(video.videoWidth, video.videoHeight));
        const width = Math.max(1, Math.round(video.videoWidth * scale));
        const height = Math.max(1, Math.round(video.videoHeight * scale));
        if (canvas.width !== width || canvas.height !== height) {
          canvas.width = width;
          canvas.height = height;
        }
        context.drawImage(video, 0, 0, width, height);
        const pixels = context.getImageData(0, 0, width, height).data;
        const luma = new Uint8ClampedArray(width * height);
        for (let i = 0, p = 0; i < pixels.length; i += 4, p++) {
          luma[p] = (pixels[i] + 2 * pixels[i + 1] + pixels[i + 2]) / 4;
        }
        const bitmap = new zxing.BinaryBitmap(new zxing.HybridBinarizer(
          new zxing.RGBLuminanceSource(luma, width, height)
        ));
        try { return cleanCode(reader.decodeWithState(bitmap).getText()); }
        catch (error) {
          if (error instanceof zxing.NotFoundException ||
              error instanceof zxing.ChecksumException ||
              error instanceof zxing.FormatException) return null;
          throw error;
        } finally { reader.reset(); }
      },
      dispose() { canvas.width = 0; canvas.height = 0; reader.reset(); },
    };
  }

  async function createDecoder() {
    // Require the full product-format set so partial native implementations
    // never quietly omit a supported 1D code. Safari and other browsers use ZXing.
    if (typeof window.BarcodeDetector === "function") {
      try {
        const supported = await window.BarcodeDetector.getSupportedFormats();
        if (NATIVE_FORMATS.every(format => supported.includes(format))) {
          const detector = new window.BarcodeDetector({ formats: NATIVE_FORMATS });
          let fallback;
          let disposed = false;
          return {
            async decode(video) {
              if (fallback) return fallback.decode(video);
              try {
                const values = [...new Set((await detector.detect(video)).map(result => cleanCode(result.rawValue)).filter(Boolean))];
                return values.length === 1 ? values[0] : null;
              } catch {
                fallback = await createFallbackDecoder();
                if (disposed) { fallback.dispose(); return null; }
                return fallback.decode(video);
              }
            },
            dispose() { disposed = true; fallback?.dispose(); },
          };
        }
      } catch { /* native capability can be unavailable even when the API exists */ }
    }
    return createFallbackDecoder();
  }

  function formatCameraError(error) {
    switch (error?.name) {
      case "NotAllowedError":
      case "PermissionDeniedError":
        return "Camera permission was denied. Allow camera access in browser settings, or enter the barcode manually.";
      case "NotFoundError":
      case "DevicesNotFoundError":
        return "No camera was found. You can type a barcode or use a USB scanner.";
      case "NotReadableError":
      case "TrackStartError":
        return "The camera is unavailable or is being used by another app. Close the camera app and try again.";
      default:
        return "Camera scanning is unavailable. You can enter the barcode manually.";
    }
  }

  function stopTracks(stream) {
    stream?.getTracks().forEach(track => track.stop());
  }

  function bind() {
    const form = document.getElementById("quick-scan");
    const button = document.getElementById("open-camera-scan");
    const dialog = document.getElementById("camera-scan-dialog");
    if (!form || !button || !dialog) return;
    const video = dialog.querySelector("video");
    const status = dialog.querySelector("#camera-scan-status");
    const input = form.querySelector("[name=barcode]");
    const inputStatus = document.getElementById("barcode-scan-status");
    let active = null;

    function setStatus(message, failed = false) {
      status.textContent = message;
      status.classList.toggle("camera-scan-error", failed);
    }
    function stop() {
      const session = active;
      active = null;
      if (!session) return;
      clearTimeout(session.timer);
      stopTracks(session.stream);
      video.pause();
      video.srcObject = null;
      session.decoder?.dispose();
    }
    function close() {
      stop();
      if (dialog.open) dialog.close();
    }
    function fail(session, message) {
      if (active !== session) return;
      stop();
      setStatus(message, true);
    }
    function success(session, code) {
      if (active !== session) return;
      close();
      input.value = code;
      input.dispatchEvent(new Event("input", { bubbles: true }));
      inputStatus.textContent = `Barcode detected: ${code}. Looking up product…`;
      // Same read/preview flow as typed barcodes and USB keyboard wedges.
      // Stock is never changed without the existing confirmation step.
      form.requestSubmit();
    }
    function queue(session) {
      if (active === session) session.timer = setTimeout(() => scanFrame(session), FRAME_INTERVAL);
    }
    async function scanFrame(session) {
      if (active !== session) return;
      if (video.readyState < 2 || !video.videoWidth || !video.videoHeight) {
        queue(session);
        return;
      }
      try {
        const code = await session.decoder.decode(video);
        if (active !== session) {
          session.decoder.dispose();
          return;
        }
        session.errors = 0;
        // Require two consecutive reads to avoid accepting a transient result.
        if (code && code === session.previous) return success(session, code);
        session.previous = code;
      } catch {
        if (active !== session) { session.decoder?.dispose(); return; }
        session.previous = null;
        if (++session.errors >= 3) {
          fail(session, "Barcode decoding failed. Close the scanner and try again, or enter the barcode manually.");
          return;
        }
      }
      queue(session);
    }
    async function start() {
      if (active || dialog.open || form.classList.contains("busy")) return;
      dialog.showModal();
      setStatus("Starting camera…");
      if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
        setStatus("Camera scanning needs HTTPS and a compatible browser. Enter the barcode manually instead.", true);
        return;
      }
      const session = { stream: null, decoder: null, timer: null, previous: null, errors: 0 };
      active = session;
      try {
        const stream = await navigator.mediaDevices.getUserMedia({
          audio: false,
          video: { facingMode: { ideal: "environment" }, width: { ideal: 1280 }, height: { ideal: 720 } },
        });
        // Permission may resolve after Cancel, navigation or a new scan.
        if (active !== session) { stopTracks(stream); return; }
        session.stream = stream;
        stream.getTracks().forEach(track => track.addEventListener("ended", () => {
          fail(session, "Camera disconnected. Enter the barcode manually or try again.");
        }, { once: true }));
        video.srcObject = stream;
        await video.play();
        if (active !== session) return;
        const decoder = await createDecoder();
        if (active !== session) { decoder.dispose(); return; }
        session.decoder = decoder;
        setStatus("Center one product barcode in the frame. Hold steady.");
        queue(session);
      } catch (error) {
        fail(session, formatCameraError(error));
      }
    }

    button.addEventListener("click", start);
    dialog.querySelector("#close-camera-scan").addEventListener("click", close);
    dialog.addEventListener("cancel", event => { event.preventDefault(); close(); });
    dialog.addEventListener("close", () => { if (!dialog.open) stop(); });
    dialog.addEventListener("click", event => { if (event.target === dialog) close(); });
    window.addEventListener("pagehide", close);
    document.addEventListener("visibilitychange", () => { if (document.hidden && dialog.open) close(); });
  }

  bind();
})();
