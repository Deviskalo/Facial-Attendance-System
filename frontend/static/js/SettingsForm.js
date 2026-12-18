(function () {
  const form = document.getElementById("settings-form");
  const statusEl = document.getElementById("settings-status");
  const slider = document.getElementById("matching_threshold");
  const sliderVal = document.getElementById("threshold-val");
  const video = document.getElementById("calib-video");
  const previewImage = document.getElementById("calib-image");
  const resultEl = document.getElementById("calib-result");
  const restoreForm = document.getElementById("restore-backup-form");
  const restoreStatusEl = document.getElementById("restore-backup-status");
  const verifyButton = document.getElementById("verify-backup");
  const verifyStatusEl = document.getElementById("verify-backup-status");
  const sourceSelect = document.getElementById("camera_source");
  const deviceSelect = document.getElementById("camera_device_id");
  const urlInput = document.getElementById("camera_url");
  const refreshButton = document.getElementById("refresh-cameras");
  const testButton = document.getElementById("test-camera");

  let previewStream = null;
  let previewRun = 0;
  let previewEl = video;

  try {
    const savedRestoreStatus = window.sessionStorage.getItem("backup-restore-status");
    if (savedRestoreStatus && restoreStatusEl) {
      restoreStatusEl.textContent = savedRestoreStatus;
      window.sessionStorage.removeItem("backup-restore-status");
    }
  } catch (err) {
    // Session storage may be blocked by the browser.
  }

  slider.addEventListener("input", () => {
    sliderVal.textContent = Number(slider.value).toFixed(2);
  });

  function cameraFormData() {
    const data = Object.fromEntries(new FormData(form).entries());
    if (sourceSelect) data.camera_source = sourceSelect.value;
    if (deviceSelect) data.camera_device_id = deviceSelect.value;
    if (urlInput) data.camera_url = urlInput.value.trim();
    return data;
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const data = cameraFormData();
    if (data.camera_source === "url") {
      if (!data.camera_url) {
        statusEl.textContent = "Enter the network camera URL.";
        if (urlInput) urlInput.focus();
        return;
      }
      let normalized;
      try {
        normalized = normalizeCameraUrl(data.camera_url);
        const parsed = new URL(normalized);
        if (!/^https?:$/.test(parsed.protocol) || !parsed.host) throw new Error("bad url");
      } catch (err) {
        statusEl.textContent = "Camera URL must be a valid http:// or https:// address.";
        if (urlInput) urlInput.focus();
        return;
      }
      data.camera_url = normalized;
      if (urlInput) urlInput.value = normalized;
    }
    const submitButton = form.querySelector('button[type="submit"]');
    if (submitButton) submitButton.disabled = true;
    statusEl.textContent = "Saving...";
    try {
      const res = await fetch("/api/settings", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      });
      const result = await res.json().catch(() => ({}));
      statusEl.textContent = res.ok
        ? "Settings saved."
        : result.detail || "Could not save settings.";
      if (res.ok) startPreview();
    } catch (err) {
      statusEl.textContent = "Save failed: " + err.message;
    } finally {
      if (submitButton) submitButton.disabled = false;
    }
  });

  if (verifyButton && verifyStatusEl) {
    verifyButton.addEventListener("click", async () => {
      const fileInput = document.getElementById("restore-backup-file");
      const file = fileInput && fileInput.files[0];
      if (!file) {
        verifyStatusEl.textContent = "Select a ZIP backup file first.";
        if (fileInput) fileInput.focus();
        return;
      }
      verifyButton.disabled = true;
      verifyStatusEl.textContent = "Checking backup...";
      try {
        const formData = new FormData();
        formData.append("file", file, file.name);
        const response = await fetch("/api/backup/verify", {
          method: "POST",
          credentials: "same-origin",
          body: formData,
        });
        const result = await response.json().catch(() => ({}));
        if (!response.ok) {
          verifyStatusEl.textContent =
            result.detail || "Could not verify this backup.";
          return;
        }
        const parts = [
          `Backup is valid. ${result.file_count} files.`,
        ];
        if (result.created_at) parts.push(`Created ${result.created_at}.`);
        parts.push(`Employees: ${result.employees}.`);
        parts.push(`Attendance records: ${result.attendance_records}.`);
        parts.push(`Face image files: ${result.face_images}.`);
        verifyStatusEl.textContent = parts.join(" ");
      } catch (err) {
        verifyStatusEl.textContent = "Verify request failed: " + err.message;
      } finally {
        verifyButton.disabled = false;
      }
    });
  }

  restoreForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const file = document.getElementById("restore-backup-file").files[0];
    if (!file) {
      restoreStatusEl.textContent = "Select a ZIP backup file first.";
      return;
    }
    const confirmed = confirm(
      "This will replace current attendance and enrollment data. A safety backup of the current data will be created first. Continue?"
    );
    if (!confirmed) return;

    const submitButton = restoreForm.querySelector('button[type="submit"]');
    submitButton.disabled = true;
    restoreStatusEl.textContent = "Validating backup and restoring data...";
    try {
      const response = await fetch("/api/backup/restore", {
        method: "POST",
        body: new FormData(restoreForm),
      });
      const result = await response.json();
      if (!response.ok) {
        restoreStatusEl.textContent = result.detail || "Could not restore this backup.";
        return;
      }
      restoreStatusEl.textContent =
        `Restore complete. Safety backup saved to ${result.safety_backup_path || result.safety_backup}. Reloading settings...`;
      try {
        window.sessionStorage.setItem("backup-restore-status", restoreStatusEl.textContent);
      } catch (err) {
        // Session storage may be blocked by the browser.
      }
      window.setTimeout(() => window.location.reload(), 1200);
    } catch (err) {
      restoreStatusEl.textContent = "Restore request failed: " + err.message;
    } finally {
      submitButton.disabled = false;
    }
  });

  function updateCameraFields() {
    const useUrl = sourceSelect && sourceSelect.value === "url";
    if (urlInput) urlInput.disabled = !useUrl;
    if (deviceSelect) deviceSelect.disabled = useUrl;
  }

  function previewCameraError(err) {
    const name = (err && err.name) || "";
    if (name === "NotAllowedError" || name === "PermissionDeniedError" || name === "SecurityError") {
      return "Permission is blocked. Allow camera access in this browser and try again.";
    }
    if (name === "NotFoundError" || name === "DevicesNotFoundError") {
      return "No camera was found. Connect a camera or choose a network camera URL.";
    }
    if (name === "NotReadableError" || name === "TrackStartError" || name === "AbortError") {
      return "The camera is busy or could not start. Close other apps that use the camera and try again.";
    }
    if (name === "OverconstrainedError") {
      return "The selected camera is not available. Choose another camera and try again.";
    }
    return (err && err.message) || "Could not start the camera.";
  }

  function normalizeCameraUrl(rawUrl) {
    let value = String(rawUrl || "").trim();
    if (!value) return "";
    if (!/^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//.test(value)) value = "http://" + value;
    return value;
  }

  function networkCameraCandidates(rawUrl) {
    const value = normalizeCameraUrl(rawUrl);
    if (!value) return [];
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
    if (parsed.protocol === "https:" && window.location.protocol !== "https:") {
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

  function stopPreview() {
    if (previewStream) {
      previewStream.getTracks().forEach((track) => track.stop());
      previewStream = null;
    }
    if (video) {
      video.hidden = false;
      video.srcObject = null;
      video.removeAttribute("src");
      video.removeAttribute("crossorigin");
      video.load();
    }
    if (previewImage) {
      previewImage.hidden = true;
      previewImage.removeAttribute("src");
      previewImage.removeAttribute("crossorigin");
      previewImage.style.opacity = "";
    }
    previewEl = video;
  }

  function waitForImage(element, timeoutMs) {
    return new Promise((resolve, reject) => {
      let done = false;
      const timer = window.setTimeout(() => {
        finish();
        reject(new Error("Camera took too long to start."));
      }, timeoutMs);
      const poll = window.setInterval(() => {
        if (element.naturalWidth > 0) {
          finish();
          resolve();
        }
      }, 100);
      function onLoad() {
        if (element.naturalWidth > 0) {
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
        window.clearTimeout(timer);
        window.clearInterval(poll);
        element.removeEventListener("load", onLoad);
        element.removeEventListener("error", onError);
      }
      if (element.naturalWidth > 0) {
        finish();
        resolve();
        return;
      }
      element.addEventListener("load", onLoad);
      element.addEventListener("error", onError);
    });
  }

  async function loadPreviewImage(url, cors, timeoutMs) {
    if (!previewImage) throw new Error("Image preview is unavailable.");
    stopPreview();
    video.hidden = true;
    if (cors) previewImage.crossOrigin = "anonymous";
    previewImage.hidden = false;
    const loaded = waitForImage(previewImage, timeoutMs);
    previewImage.src = url;
    await loaded;
  }

  async function loadPreviewVideo(url, cors, timeoutMs) {
    stopPreview();
    if (cors) video.crossOrigin = "anonymous";
    const ready = waitForVideo(video, timeoutMs);
    video.src = url;
    video.play().catch(() => {});
    await ready;
  }

  async function loadNetworkPreview(rawUrl) {
    const candidates = networkCameraCandidates(rawUrl);
    let lastError = null;
    for (const cors of [true, false]) {
      for (const url of candidates) {
        try {
          await loadPreviewImage(url, cors, 3000);
          if (!cors && previewImage) previewImage.style.opacity = "1";
          previewEl = previewImage;
          return { cors };
        } catch (err) {
          lastError = err;
        }
        try {
          await loadPreviewVideo(url, cors, 3000);
          previewEl = video;
          return { cors };
        } catch (err) {
          lastError = err;
        }
      }
    }
    stopPreview();
    throw lastError || new Error("Could not load the network camera stream.");
  }

  function waitForVideo(element, timeoutMs) {
    return new Promise((resolve, reject) => {
      if (element.readyState >= 2 && element.videoWidth) {
        resolve();
        return;
      }
      const timer = window.setTimeout(() => {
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
        window.clearTimeout(timer);
        element.removeEventListener("loadeddata", onReady);
        element.removeEventListener("error", onError);
      }
      element.addEventListener("loadeddata", onReady);
      element.addEventListener("error", onError);
    });
  }

  async function loopCalib(run) {
    if (run !== previewRun || !previewEl) return;
    const ready = previewEl === video
      ? previewEl.videoWidth && previewEl.readyState >= 2
      : previewEl.naturalWidth > 0;
    if (!ready) {
      window.setTimeout(() => loopCalib(run), 400);
      return;
    }
    const width = previewEl === video ? previewEl.videoWidth : previewEl.naturalWidth;
    const height = previewEl === video ? previewEl.videoHeight : previewEl.naturalHeight;
    const scratch = document.createElement("canvas");
    scratch.width = 480;
    scratch.height = Math.round((height / width) * 480) || 270;
    let image;
    try {
      scratch.getContext("2d").drawImage(previewEl, 0, 0, scratch.width, scratch.height);
      image = scratch.toDataURL("image/jpeg", 0.7);
    } catch (err) {
      resultEl.textContent =
        "Camera is visible, but this stream does not allow frame capture. Check the camera CORS setting.";
      return;
    }
    try {
      const res = await fetch("/api/preview-match", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ image }),
      });
      const data = await res.json();
      if (run !== previewRun) return;
      if (!data.matches || !data.matches.length) {
        resultEl.textContent =
          (data.quality && data.quality.issues && data.quality.issues[0]) ||
          "No enrolled matches yet.";
      } else {
        resultEl.innerHTML = data.matches
          .map((m) => {
            const flag = m.would_match ? "MATCH" : "no match";
            return `${m.name} — distance ${m.distance.toFixed(3)} (${flag})`;
          })
          .join("<br>");
      }
    } catch (err) {
      if (run === previewRun) resultEl.textContent = "Preview unavailable.";
    }
    if (run === previewRun) window.setTimeout(() => loopCalib(run), 700);
  }

  async function startPreview() {
    if (!video) return;
    previewRun += 1;
    const run = previewRun;
    stopPreview();
    resultEl.textContent = "Starting camera preview...";
    const source = sourceSelect ? sourceSelect.value : "device";
    if (source === "url") {
      const raw = (urlInput ? urlInput.value : "").trim();
      if (!raw) {
        resultEl.textContent = "Enter the network camera URL to test it.";
        return;
      }
      const url = normalizeCameraUrl(raw);
      if (urlInput) urlInput.value = url;
      resultEl.textContent = "Starting network camera...";
      try {
        const loaded = await loadNetworkPreview(url);
        if (run !== previewRun) return;
        resultEl.textContent = loaded.cors
          ? "Network camera ready."
          : "Network camera is visible. Frame capture may need CORS on the camera.";
        loopCalib(run);
      } catch (err) {
        if (run === previewRun) {
          resultEl.textContent =
            "Network camera unavailable: " + err.message +
            " Check the camera URL and that the camera is on.";
        }
      }
      return;
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      resultEl.textContent = "Camera access is unavailable in this browser.";
      return;
    }
    if (!window.isSecureContext) {
      resultEl.textContent = "Open this page on localhost or HTTPS to use a camera here.";
      return;
    }
    const constraints = {
      width: { ideal: 1280 },
      height: { ideal: 720 },
    };
    if (deviceSelect && deviceSelect.value) {
      constraints.deviceId = { exact: deviceSelect.value };
    } else {
      constraints.facingMode = "user";
    }
    try {
      previewEl = video;
      previewStream = await navigator.mediaDevices.getUserMedia({ video: constraints });
      if (run !== previewRun) {
        previewStream.getTracks().forEach((track) => track.stop());
        previewStream = null;
        return;
      }
      video.srcObject = previewStream;
      await video.play();
      resultEl.textContent = "Camera ready. Show a face to preview matching.";
      loopCalib(run);
    } catch (err) {
      if (run === previewRun) {
        resultEl.textContent = "Camera unavailable: " + previewCameraError(err);
      }
    }
  }

  async function refreshCameras() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) return;
    const current = deviceSelect ? deviceSelect.value : "";
    try {
      const probe = await navigator.mediaDevices.getUserMedia({ video: true, audio: false });
      probe.getTracks().forEach((track) => track.stop());
    } catch (err) {
      // Permission may already be granted or denied; still try to list devices.
    }
    const devices = await navigator.mediaDevices.enumerateDevices();
    const cameras = devices.filter((device) => device.kind === "videoinput");
    deviceSelect.replaceChildren();
    const defaultOption = document.createElement("option");
    defaultOption.value = "";
    defaultOption.textContent = "Default camera";
    deviceSelect.appendChild(defaultOption);
    cameras.forEach((camera, index) => {
      const option = document.createElement("option");
      option.value = camera.deviceId;
      option.textContent = camera.label || `Camera ${index + 1}`;
      if (camera.deviceId === current) option.selected = true;
      deviceSelect.appendChild(option);
    });
    if (current && !cameras.some((camera) => camera.deviceId === current)) {
      const savedOption = document.createElement("option");
      savedOption.value = current;
      savedOption.textContent = "Saved camera (" + current.slice(0, 12) + "...)";
      savedOption.selected = true;
      deviceSelect.appendChild(savedOption);
    }
  }

  if (sourceSelect) {
    sourceSelect.addEventListener("change", updateCameraFields);
    updateCameraFields();
  }
  if (refreshButton) {
    refreshButton.addEventListener("click", () => {
      resultEl.textContent = "Looking for cameras...";
      refreshCameras()
        .then(() => {
          resultEl.textContent = "Camera list updated.";
          return startPreview();
        })
        .catch(() => {
          resultEl.textContent = "Could not list cameras.";
        });
    });
  }
  if (testButton) {
    testButton.addEventListener("click", () => {
      startPreview();
    });
  }

  const initialSource = sourceSelect ? sourceSelect.value : "device";
  if (initialSource === "url") {
    startPreview();
  } else {
    refreshCameras()
      .catch(() => {})
      .then(() => startPreview());
  }
})();
