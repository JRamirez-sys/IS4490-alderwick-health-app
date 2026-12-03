(() => {
  const form = document.getElementById("absence-document-form");
  if (!form) return;

  const button = document.getElementById("generate-absence-wording");
  const status = document.getElementById("absence-draft-status");
  const draft = document.getElementById("id_draft_text");
  const csrfToken = form.querySelector("[name=csrfmiddlewaretoken]").value;

  button.addEventListener("click", async () => {
    button.disabled = true;
    status.textContent = "Generating general wording…";

    try {
      const response = await fetch(form.dataset.draftEndpoint, {
        method: "POST",
        credentials: "same-origin",
        headers: { "X-CSRFToken": csrfToken },
        body: "{}",
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "The note draft could not be generated.");
      if (typeof data.draft !== "string" || !data.draft.trim()) {
        throw new Error("The note draft was incomplete. You can enter the wording manually.");
      }

      draft.value = data.draft;
      draft.focus();
      status.textContent = "Draft ready. Review and edit it before downloading.";
    } catch (error) {
      status.textContent = error.message || "The note draft could not be generated. Try again or enter wording manually.";
    } finally {
      button.disabled = false;
    }
  });
})();
