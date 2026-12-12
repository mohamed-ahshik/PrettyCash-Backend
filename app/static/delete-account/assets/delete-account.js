(() => {
  let config = {};
  try {
    config = JSON.parse(document.body.dataset.config || "{}");
  } catch {
    config = {};
  }
  window.PrettyCashDeletionConfig = config;
})();
