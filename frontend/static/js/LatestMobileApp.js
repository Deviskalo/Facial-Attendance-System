(function () {
  const title = document.getElementById("mobile-app-title");
  const description = document.getElementById("mobile-app-description");
  const download = document.getElementById("mobile-app-download");
  const buildPage = document.getElementById("mobile-app-builds");

  if (!title || !description || !download) return;

  async function showLatestApp() {
    try {
      const response = await fetch("/api/v1/mobile/app", {
        headers: { Accept: "application/json" },
      });
      if (!response.ok) throw new Error(`The host returned HTTP ${response.status}.`);

      const release = await response.json();
      if (!release.available || !release.download_url) {
        title.textContent = "No Android APK is published yet.";
        description.textContent =
          "When a new preview build finishes, its APK link appears here.";
        return;
      }

      const built = release.built_at
        ? new Date(release.built_at).toLocaleDateString(undefined, {
            year: "numeric",
            month: "short",
            day: "numeric",
          })
        : null;
      title.textContent = built
        ? `Android preview APK is available (${built}).`
        : "Android preview APK is available.";
      description.textContent = release.notes
        ? release.notes
        : "Download the signed APK, open it on the Android phone, and confirm the install.";
      download.href = release.download_url;
      download.classList.remove("hidden");
      if (buildPage) {
        buildPage.href = release.project_url;
      }
    } catch (error) {
      title.textContent = "Could not load the Android APK link.";
      description.textContent =
        "Check that the attendance host is running, then reload this page.";
      console.error("Could not load the mobile app release:", error);
    }
  }

  showLatestApp();
})();
