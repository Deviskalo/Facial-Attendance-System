(function () {
  const video = document.getElementById("kiosk-video");
  const networkImage = document.getElementById("kiosk-network-image");
  const canvas = document.getElementById("kiosk-canvas");
  const overlaysEl = document.getElementById("kiosk-overlays");
  const toastEl = document.getElementById("kiosk-toast");
  const clockEl = document.getElementById("kiosk-clock");
  const cameraStatusEl = document.getElementById("kiosk-camera-status");
  const serviceStatusEl = document.getElementById("kiosk-service-status");
  const welcomeEl = document.getElementById("kiosk-welcome");
  const ctx = canvas.getContext("2d");
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const kioskToken = window.kioskToken || null;
  let cameraSettings = window.kioskCameraSettings || {};
  let socket;
  let cameraStream;
  let lastToast = 0;
  let sendBusy = false;
  let authorized = false;
  let lastOverlay = { faces: [], frame_size: [1280, 720] };
  let reconnectTimer = null;
  let captureBlocked = false;
  let streamSource = video;
  let cameraRetryTimer = null;
  let cameraLoopsStarted = false;
  let cameraErrorShown = false;
  let stoppingStream = false;

  function setStatus(element, state, message) {
    element.className = "status-item " + state;
    element.replaceChildren(document.createElement("i"), document.createTextNode(message));
    element.firstChild.className = "status-dot";
  }

  function cameraPermissionBlocked(err) {
    const name = (err && err.name) || "";
    return name === "NotAllowedError" || name === "PermissionDeniedError" || name === "SecurityError";
  }

  function cameraErrorMessage(err) {
    const name = (err && err.name) || "";
    if (cameraPermissionBlocked(err)) {
      return "Camera permission is blocked. Allow camera access in this browser, then reload the kiosk.";
    }
    if (name === "NotFoundError" || name === "DevicesNotFoundError") {
      return "No camera was found. Connect a camera or choose a network camera URL in Settings.";
    }
    if (name === "NotReadableError" || name === "TrackStartError" || name === "AbortError") {
      return "The camera is busy or could not start. Close other apps that use the camera, then try again.";
    }
    if (name === "OverconstrainedError") {
      return "The saved camera is not available. Choose another camera in Settings.";
    }
    return (err && err.message) || "Could not start the camera.";
  }

  function audioEnabled() {
    const value = cameraSettings.audio_enabled;
    if (value === undefined || value === null || value === "") return true;
    return value === 1 || value === "1" || value === true;
  }

  function applyWelcomeMessage() {
    if (!welcomeEl) return;
    const message = String(cameraSettings.welcome_message || "").trim();
    welcomeEl.textContent = message;
    welcomeEl.hidden = !message;
  }

  function tickClock() {
    clockEl.textContent = new Date().toLocaleString();
  }
  setInterval(tickClock, 1000);
  tickClock();

  function showToast(toast) {
    if (!toast) return;
    const now = Date.now();
    if (now - lastToast < 2500 && toastEl.textContent === toast.message) return;
    lastToast = now;
    toastEl.textContent = toast.message;
    toastEl.className = "toast show " + (toast.type || "info");
    if (audioEnabled() && window.speechSynthesis) {
      const utter = new SpeechSynthesisUtterance(toast.message);
      utter.rate = 1;
      window.speechSynthesis.cancel();
      window.speechSynthesis.speak(utter);
    }
    setTimeout(() => toastEl.classList.remove("show"), 3200);
  }

  function connect(kioskId) {
    clearTimeout(reconnectTimer);
    const path = kioskId ? `/ws/kiosk/${kioskId}` : "/ws/kiosk";
    authorized = false;
    setStatus(serviceStatusEl, "warning", "Connecting to attendance service");
    socket = new WebSocket(`${proto}://${location.host}${path}`);
    socket.binaryType = "arraybuffer";
    socket.onopen = () => {
      if (kioskToken) {
        socket.send(JSON.stringify({ type: "auth", token: kioskToken }));
        setStatus(serviceStatusEl, "warning", "Authorizing this kiosk");
        return;
      }
      setStatus(serviceStatusEl, "warning", "Waiting for this device to be allowed");
    };
    socket.onerror = () => {
      setStatus(serviceStatusEl, "error", "Attendance service connection error");
    };
    socket.onclose = (ev) => {
      authorized = false;
      if (ev.code === 1008) {
        setStatus(serviceStatusEl, "error", "Kiosk not paired · open the pairing link from Admin → Kiosks, then reload");
        return;
      }
      setStatus(serviceStatusEl, "error", "Service disconnected · reconnecting");
      reconnectTimer = setTimeout(() => connect(kioskId), 1200);
    };
    socket.onmessage = (ev) => {
      const data = JSON.parse(ev.data);
      if (data.type === "auth") {
        authorized = Boolean(data.ok);
        if (authorized) {
          setStatus(serviceStatusEl, "ready", "Attendance service connected");
        } else {
          setStatus(serviceStatusEl, "error", "Kiosk token rejected · create a new pairing link");
        }
        return;
      }
      lastOverlay = data;
      updateOverlays();
      if (data.toast) showToast(data.toast);
    };
  }

  function color(name) {
    if (name === "green") return "#22c55e";
    if (name === "red") return "#ef4444";
    return "#eab308";
  }

  function streamSize() {
    if (streamSource === networkImage) {
      return {
        width: networkImage.naturalWidth || 1280,
        height: networkImage.naturalHeight || 720,
      };
    }
    return { width: video.videoWidth || 1280, height: video.videoHeight || 720 };
  }

  function draw() {
    const size = streamSize();
    if (canvas.width !== size.width) canvas.width = size.width;
    if (canvas.height !== size.height) canvas.height = size.height;
    ctx.save();
    ctx.translate(canvas.width, 0);
    ctx.scale(-1, 1);
    ctx.drawImage(streamSource, 0, 0, canvas.width, canvas.height);
    ctx.restore();
    updateOverlays();
  }

  function updateOverlays() {
    const data = lastOverlay;
    const fw = (data.frame_size && data.frame_size[0]) || canvas.width;
    const fh = (data.frame_size && data.frame_size[1]) || canvas.height;
    const bounds = overlaysEl.getBoundingClientRect();
    if (!bounds.width || !bounds.height || !canvas.width || !canvas.height) return;
    const scale = Math.max(bounds.width / canvas.width, bounds.height / canvas.height);
    const offsetX = (bounds.width - canvas.width * scale) / 2;
    const offsetY = (bounds.height - canvas.height * scale) / 2;
    const boxes = (data.faces || []).map((face) => {
      const [x1, y1, x2, y2] = face.bbox;
      const box = document.createElement("div");
      const faceColor = color(face.color);
      const mirroredLeft = canvas.width - x2 * canvas.width / fw;
      box.className = "face-box";
      box.style.setProperty("--face-color", faceColor);
      box.style.left = `${offsetX + mirroredLeft * scale}px`;
      box.style.top = `${offsetY + y1 * canvas.height / fh * scale}px`;
      box.style.width = `${(x2 - x1) * canvas.width / fw * scale}px`;
      box.style.height = `${(y2 - y1) * canvas.height / fh * scale}px`;
      if (face.name) {
        const label = document.createElement("span");
        label.className = "face-box-label";
        label.textContent = face.name;
        box.appendChild(label);
      }
      return box;
    });
    overlaysEl.replaceChildren(...boxes);
  }

  function resolutionSize() {
    const match = String(cameraSettings.camera_resolution || "1280x720").match(/^(\d+)x(\d+)$/);
    if (!match) return { width: 1280, height: 720 };
    return { width: Number(match[1]), height: Number(match[2]) };
  }

  function captureDelayMs() {
    const fps = Number(cameraSettings.camera_fps);
    if (!fps) return 280;
    return Math.max(16, Math.round(1000 / Math.min(60, Math.max(1, fps))));
  }

  function waitForVideo(timeoutMs) {
    return new Promise((resolve, reject) => {
      if (video.readyState >= 2 && video.videoWidth) {
        resolve();
        return;
      }
      const timer = setTimeout(() => {
        cleanup();
        reject(new Error("Camera took too long to start."));
      }, timeoutMs);
      function onReady() {
        cleanup();
        resolve();
      }
      function onError() {
        cleanup();
        reject(new Error("Could not load the camera stream."));
      }
      function cleanup() {
        clearTimeout(timer);
        video.removeEventListener("loadeddata", onReady);
        video.removeEventListener("error", onError);
      }
      video.addEventListener("loadeddata", onReady);
      video.addEventListener("error", onError);
    });
  }

  function waitForImage(timeoutMs) {
    return new Promise((resolve, reject) => {
      let done = false;
      const timer = setTimeout(() => {
        finish();
        reject(new Error("Camera took too long to start."));
      }, timeoutMs);
      const poll = setInterval(() => {
        if (networkImage.naturalWidth > 0) {
          finish();
          resolve();
        }
      }, 100);
      function onLoad() {
        if (networkImage.naturalWidth > 0) {
          finish();
          resolve();
        }
      }
      function onError() {
        finish();
        reject(new Error("Could not load the camera stream."));
      }
      function finish() {
        if (done) return;
        done = true;
        clearTimeout(timer);
        clearInterval(poll);
        networkImage.removeEventListener("load", onLoad);
        networkImage.removeEventListener("error", onError);
      }
      if (networkImage.naturalWidth > 0) {
        finish();
        resolve();
        return;
      }
      networkImage.addEventListener("load", onLoad);
      networkImage.addEventListener("error", onError);
    });
  }

  function networkCameraCandidates(rawUrl) {
    let value = String(rawUrl || "").trim();
    if (!value) return [];
    if (!/^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//.test(value)) value = "http://" + value;
    let parsed;
    try {
      parsed = new URL(value);
    } catch (err) {
      return [value];
    }
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return [value];
    const paths = parsed.pathname && parsed.pathname !== "/"
      ? [parsed.pathname]
      : ["/video", "/videofeed", "/"];
    const schemes = [parsed.protocol];
    if (parsed.protocol === "https:" && location.protocol !== "https:") {
      schemes.unshift("http:");
    }
    const candidates = [];
    schemes.forEach((scheme) => {
      paths.forEach((path) => {
        const candidate = new URL(parsed.toString());
        candidate.protocol = scheme;
        candidate.pathname = path;
        const href = candidate.toString();
        if (!candidates.includes(href)) candidates.push(href);
      });
    });
    return candidates;
  }

  function resetNetworkElements() {
    networkImage.onerror = null;
    video.onerror = null;
    video.onended = null;
    networkImage.hidden = true;
    networkImage.removeAttribute("src");
    networkImage.removeAttribute("crossorigin");
    networkImage.style.opacity = "";
    video.pause();
    video.removeAttribute("src");
    video.removeAttribute("crossorigin");
    video.srcObject = null;
    video.load();
  }

  function stopCameraStream() {
    if (!cameraStream) return;
    stoppingStream = true;
    cameraStream.getTracks().forEach((track) => track.stop());
    cameraStream = null;
    setTimeout(() => {
      stoppingStream = false;
    }, 0);
  }

  function scheduleCameraReconnect(message) {
    if (cameraSettings.camera_enabled === "false") return;
    if (cameraRetryTimer) return;
    stopCameraStream();
    resetNetworkElements();
    setStatus(cameraStatusEl, "warning", message || "Camera disconnected · reconnecting");
    cameraRetryTimer = setTimeout(() => {
      cameraRetryTimer = null;
      startCamera(true);
    }, 3000);
  }

  async function loadImageStream(url, cors, timeoutMs) {
    resetNetworkElements();
    if (cors) networkImage.crossOrigin = "anonymous";
    networkImage.hidden = false;
    const loaded = waitForImage(timeoutMs);
    networkImage.src = url;
    await loaded;
  }

  async function loadVideoStream(url, cors, timeoutMs) {
    resetNetworkElements();
    if (cors) video.crossOrigin = "anonymous";
    const ready = waitForVideo(timeoutMs);
    video.src = url;
    video.play().catch(() => {});
    await ready;
  }

  async function startNetworkCamera() {
    const candidates = networkCameraCandidates(cameraSettings.camera_url);
    if (!candidates.length) throw new Error("No network camera URL is set.");
    captureBlocked = false;
    let lastError = null;
    for (const cors of [true, false]) {
      for (const url of candidates) {
        try {
          await loadImageStream(url, cors, 3000);
          streamSource = networkImage;
          if (!cors) {
            captureBlocked = true;
            networkImage.style.opacity = "1";
            setStatus(cameraStatusEl, "warning", "Network camera ready · frame capture needs CORS");
          } else {
            setStatus(cameraStatusEl, "ready", "Network camera ready");
          }
          networkImage.onerror = () => {
            scheduleCameraReconnect("Network camera disconnected · reconnecting");
          };
          return;
        } catch (err) {
          lastError = err;
        }
      }
    }
    for (const cors of [true, false]) {
      for (const url of candidates) {
        try {
          await loadVideoStream(url, cors, 3000);
          streamSource = video;
          if (!cors) captureBlocked = true;
          setStatus(cameraStatusEl, cors ? "ready" : "warning", cors ? "Network camera ready" : "Network camera ready · frame capture needs CORS");
          video.onerror = () => {
            scheduleCameraReconnect("Network camera disconnected · reconnecting");
          };
          return;
        } catch (err) {
          lastError = err;
        }
      }
    }
    resetNetworkElements();
    throw new Error(
      "The network camera is not reachable. Check the camera URL and that the camera is on."
    );
  }

  async function startDeviceCamera() {
    if (!window.isSecureContext) {
      throw new Error(
        "This page is using HTTP on a network address. Use the desktop app, open it on this computer via localhost, or serve it over HTTPS for other devices."
      );
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      throw new Error("Camera access is unavailable in this browser.");
    }
    const size = resolutionSize();
    const videoConstraints = {
      width: { ideal: size.width },
      height: { ideal: size.height },
    };
    if (cameraSettings.camera_device_id) {
      videoConstraints.deviceId = { exact: cameraSettings.camera_device_id };
    } else {
      videoConstraints.facingMode = "user";
    }
    stopCameraStream();
    cameraStream = await navigator.mediaDevices.getUserMedia({
      video: videoConstraints,
      audio: false,
    });
    resetNetworkElements();
    networkImage.hidden = true;
    streamSource = video;
    video.srcObject = cameraStream;
    await video.play();
    setStatus(cameraStatusEl, "ready", "Camera ready");
    cameraStream.getVideoTracks().forEach((track) => {
      track.addEventListener("ended", () => {
        if (!stoppingStream && cameraSettings.camera_source !== "url") {
          scheduleCameraReconnect("Camera disconnected · reconnecting");
        }
      });
    });
  }

  function startFrameLoop() {
    const scratch = document.createElement("canvas");
    function sendFrame() {
      const size = streamSize();
      const frameReady = streamSource === networkImage
        ? networkImage.naturalWidth > 0
        : video.videoWidth > 0;
      if (socket && socket.readyState === 1 && authorized && !sendBusy && frameReady && size.width) {
        if (captureBlocked) {
          setStatus(cameraStatusEl, "warning", "Network camera blocks frame capture (enable CORS)");
        } else {
          const target = resolutionSize();
          scratch.width = Math.min(640, target.width);
          scratch.height = Math.round((size.height / size.width) * scratch.width) || 360;
          try {
            scratch.getContext("2d").drawImage(streamSource, 0, 0, scratch.width, scratch.height);
            scratch.toBlob(
              (blob) => {
                if (!blob || !socket || socket.readyState !== 1) return;
                sendBusy = true;
                blob.arrayBuffer().then((buf) => {
                  socket.send(buf);
                  sendBusy = false;
                }).catch(() => { sendBusy = false; });
              },
              "image/jpeg",
              0.7
            );
          } catch (err) {
            captureBlocked = true;
            setStatus(cameraStatusEl, "warning", "Network camera blocks frame capture (enable CORS)");
          }
        }
      }
      setTimeout(sendFrame, captureDelayMs());
    }
    sendFrame();
  }

  function startDrawLoop() {
    const loop = () => {
      const size = streamSize();
      if (size.width && (streamSource !== video || video.videoWidth)) {
        try {
          draw();
        } catch (err) {
          // A cross-origin frame can block canvas drawing; keep the overlay loop alive.
        }
      }
      requestAnimationFrame(loop);
    };
    requestAnimationFrame(loop);
  }

  function startLoopsOnce() {
    if (cameraLoopsStarted) return;
    cameraLoopsStarted = true;
    startFrameLoop();
    startDrawLoop();
  }

  async function startCamera(isRetry) {
    applyWelcomeMessage();
    if (cameraSettings.camera_enabled === "false") {
      setStatus(cameraStatusEl, "warning", "Camera disabled in settings");
      return;
    }
    setStatus(cameraStatusEl, "warning", isRetry ? "Reconnecting to camera" : "Starting camera");
    try {
      if (cameraSettings.camera_source === "url") {
        await startNetworkCamera();
      } else {
        await startDeviceCamera();
      }
      cameraErrorShown = false;
      startLoopsOnce();
    } catch (err) {
      const message = cameraErrorMessage(err);
      if (!cameraErrorShown) {
        cameraErrorShown = true;
        toastEl.textContent = "Camera unavailable: " + message;
        toastEl.className = "toast show late";
      }
      if (cameraPermissionBlocked(err)) {
        setStatus(cameraStatusEl, "error", "Camera permission is blocked");
        return;
      }
      scheduleCameraReconnect("Camera unavailable · retrying");
    }
  }

  async function loadRuntimeSettings() {
    const kioskId = window.kioskId || null;
    if (!kioskId) return;
    try {
      const headers = {};
      if (kioskToken) headers.Authorization = "Bearer " + kioskToken;
      const res = await fetch("/api/kiosks/" + kioskId + "/runtime-settings", {
        credentials: "same-origin",
        headers,
      });
      if (!res.ok) return;
      const data = await res.json();
      cameraSettings = Object.assign({}, cameraSettings, data);
    } catch (err) {
      // Keep the settings rendered into the page.
    }
  }

  const kioskId = window.kioskId || null;
  connect(kioskId);

  window.kioskStream = {
    reconnect: (id) => {
      connect(id);
    },
  };

  loadRuntimeSettings()
    .catch(() => {})
    .then(() => startCamera(false));
})();
