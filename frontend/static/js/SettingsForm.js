(function () {
  const form = document.getElementById("settings-form");
  const statusEl = document.getElementById("settings-status");
  const slider = document.getElementById("matching_threshold");
  const sliderVal = document.getElementById("threshold-val");
  const video = document.getElementById("calib-video");
  const resultEl = document.getElementById("calib-result");
  const restoreForm = document.getElementById("restore-backup-form");
  const restoreStatusEl = document.getElementById("restore-backup-status");
  const sourceSelect = document.getElementById("camera_source");
  const deviceSelect = document.getElementById("camera_device_id");
  const urlInput = document.getElementById("camera_url");
  const refreshButton = document.getElementById("refresh-cameras");
  const testButton = document.getElementById("test-camera");

  let previewStream = null;
  let previewRun = 0;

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
      if (!/^https?:\/\//i.test(data.camera_url)) {
        statusEl.textContent = "Camera URL must start with http:// or https://.";
        if (urlInput) urlInput.focus();
        return;
      }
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
        `Restore complete. Safety backup saved as ${result.safety_backup}. Reloading settings...`;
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

  function stopPreview() {
    if (previewStream) {
      previewStream.getTracks().forEach((track) => track.stop());
      previewStream = null;
    }
    if (video) {
      video.srcObject = null;
      video.removeAttribute("src");
      video.removeAttribute("crossorigin");
      video.load();
    }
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
    if (run !== previewRun || !video) return;
    if (!video.videoWidth || video.readyState < 2) {
      window.setTimeout(() => loopCalib(run), 400);
      return;
    }
    const scratch = document.createElement("canvas");
    scratch.width = 480;
    scratch.height = Math.round((video.videoHeight / video.videoWidth) * 480) || 270;
    let image;
    try {
      scratch.getContext("2d").drawImage(video, 0, 0, scratch.width, scratch.height);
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
      const url = (urlInput ? urlInput.value : "").trim();
      if (!url) {
        resultEl.textContent = "Enter the network camera URL to test it.";
        return;
      }
      try {
        video.crossOrigin = "anonymous";
        video.src = url;
        await video.play();
        await waitForVideo(video, 8000);
        resultEl.textContent = "Network camera ready.";
        loopCalib(run);
      } catch (err) {
        if (run !== previewRun) return;
        stopPreview();
        try {
          video.src = url;
          await video.play();
          await waitForVideo(video, 8000);
          resultEl.textContent =
            "Network camera is visible. Frame capture may need CORS on the camera.";
          loopCalib(run);
        } catch (retryErr) {
          if (run === previewRun) {
            resultEl.textContent = "Network camera unavailable: " + retryErr.message;
          }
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
        resultEl.textContent = "Camera unavailable: " + err.message;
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
