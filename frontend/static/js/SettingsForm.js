(function () {
  const form = document.getElementById("settings-form");
  const statusEl = document.getElementById("settings-status");
  const slider = document.getElementById("matching_threshold");
  const sliderVal = document.getElementById("threshold-val");
  const video = document.getElementById("calib-video");
  const resultEl = document.getElementById("calib-result");
  const restoreForm = document.getElementById("restore-backup-form");
  const restoreStatusEl = document.getElementById("restore-backup-status");

  slider.addEventListener("input", () => {
    sliderVal.textContent = Number(slider.value).toFixed(2);
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const data = Object.fromEntries(new FormData(form).entries());
    const res = await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    });
    const result = await res.json();
    statusEl.textContent = res.ok
      ? "Settings saved."
      : result.detail || "Could not save settings.";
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

  async function loopCalib() {
    if (!video.videoWidth) return requestAnimationFrame(loopCalib);
    const scratch = document.createElement("canvas");
    scratch.width = 480;
    scratch.height = Math.round((video.videoHeight / video.videoWidth) * 480) || 270;
    scratch.getContext("2d").drawImage(video, 0, 0, scratch.width, scratch.height);
    const image = scratch.toDataURL("image/jpeg", 0.7);
    try {
      const res = await fetch("/api/preview-match", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ image }),
      });
      const data = await res.json();
      if (!data.matches || !data.matches.length) {
        resultEl.textContent = (data.quality && data.quality.issues && data.quality.issues[0]) || "No enrolled matches yet.";
      } else {
        resultEl.innerHTML = data.matches
          .map((m) => {
            const flag = m.would_match ? "MATCH" : "no match";
            return `${m.name} — distance ${m.distance.toFixed(3)} (${flag})`;
          })
          .join("<br>");
      }
    } catch (err) {
      resultEl.textContent = "Preview unavailable.";
    }
    setTimeout(loopCalib, 700);
  }

  const sourceSelect = document.getElementById("camera_source");
  const deviceSelect = document.getElementById("camera_device_id");
  const urlInput = document.getElementById("camera_url");
  const refreshButton = document.getElementById("refresh-cameras");

  function updateCameraFields() {
    const useUrl = sourceSelect && sourceSelect.value === "url";
    if (urlInput) urlInput.disabled = !useUrl;
    if (deviceSelect) deviceSelect.disabled = useUrl;
  }

  async function refreshCameras() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) return;
    try {
      await navigator.mediaDevices.getUserMedia({ video: true, audio: false });
    } catch (err) {
      // Permission may already be granted or denied; still try to list devices.
    }
    const devices = await navigator.mediaDevices.enumerateDevices();
    const cameras = devices.filter((device) => device.kind === "videoinput");
    const selected = deviceSelect.value;
    deviceSelect.replaceChildren();
    const defaultOption = document.createElement("option");
    defaultOption.value = "";
    defaultOption.textContent = "Default camera";
    deviceSelect.appendChild(defaultOption);
    cameras.forEach((camera, index) => {
      const option = document.createElement("option");
      option.value = camera.deviceId;
      option.textContent = camera.label || `Camera ${index + 1}`;
      if (camera.deviceId === selected) option.selected = true;
      deviceSelect.appendChild(option);
    });
  }

  if (sourceSelect) {
    sourceSelect.addEventListener("change", updateCameraFields);
    updateCameraFields();
  }
  if (refreshButton) {
    refreshButton.addEventListener("click", () => {
      refreshCameras().catch(() => {});
    });
  }
  refreshCameras().catch(() => {});

  if (video) {
    navigator.mediaDevices
      .getUserMedia({ video: true, audio: false })
      .then((stream) => {
        video.srcObject = stream;
        return video.play();
      })
      .then(() => loopCalib())
      .catch(() => {
        resultEl.textContent = "Enable the camera to preview matching.";
      });
  }
})();
