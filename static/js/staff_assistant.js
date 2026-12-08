(() => {
  function initWidget(widget) {
    const form = widget.querySelector("[data-assistant-form]");
    if (!form || form.dataset.assistantInitialized) return;
    form.dataset.assistantInitialized = "true";

    const input = widget.querySelector("[data-assistant-input]");
    const submit = widget.querySelector("[data-assistant-submit]");
    const status = widget.querySelector("[data-assistant-status]");
    const transcript = widget.querySelector("[data-assistant-messages]");
    const csrfToken = form.querySelector("[name=csrfmiddlewaretoken]").value;
    const conversation = [];
    let conversationId = crypto.randomUUID();
    const newChat = widget.querySelector("[data-assistant-new-chat]");
    const patientStatus = widget.querySelector("[data-assistant-patient]");
    function resetChat() {
      conversationId = crypto.randomUUID();
      conversation.length = 0;
      transcript.replaceChildren();
      if (patientStatus) patientStatus.textContent = "No patient selected";
      status.textContent = "";
    }
    newChat?.addEventListener("click", () => {
      resetChat();
      addMessage("assistant", "How can I help? Tell me what you would like to do.");
      input.focus();
    });
    const mode = widget.querySelector("[data-assistant-mode]");
    let previousMode = mode?.value || "auto";
    mode?.addEventListener("change", async () => {
      const nextMode = mode.value;
      conversation.length = 0;
      transcript.replaceChildren();
      // Explicitly clear private server context before sending any general-mode text.
      if (previousMode === "records" && nextMode !== "records") {
        mode.disabled = true;
        submit.disabled = true;
        try {
          const response = await fetch(form.dataset.endpoint, {
            method: "POST",
            credentials: "same-origin",
            headers: {"Content-Type": "application/json", "X-CSRFToken": csrfToken},
            body: JSON.stringify({mode: "records", conversation_id: conversationId, messages: [{role: "user", content: "clear patient"}]}),
          });
          if (!response.ok) throw new Error("Could not clear record context.");
        } catch (error) {
          mode.value = "records";
          addMessage("assistant", "Could not safely leave patient-record mode. Try switching again.");
          return;
        } finally {
          mode.disabled = false;
          submit.disabled = false;
        }
      }
      resetChat();
      previousMode = mode.value;
      addMessage("assistant", mode.value === "records" ? "Tell me what you would like to do." : "Ask about practice policies, public information, or general medicine.");
    });

    function addMessage(role, text, sources = [], engine = "") {
      const message = document.createElement("article");
      message.className = `assistant-message ${role === "user" ? "assistant-message-user" : "assistant-message-bot"}`;

      const label = document.createElement("strong");
      label.textContent = role === "user" ? "You" : engine === "gemini" ? "Employee assistant · Gemini" : engine === "database" ? "Employee assistant · Database lookup/action" : "Employee assistant";
      message.appendChild(label);

      const body = document.createElement("p");
      body.textContent = text;
      message.appendChild(body);

      if (sources.length) {
        const sourceLabel = document.createElement("strong");
        sourceLabel.textContent = "Sources";
        message.appendChild(sourceLabel);
        const list = document.createElement("ul");
        for (const source of sources) {
          const item = document.createElement("li");
          const link = document.createElement("a");
          link.href = source.url;
          link.textContent = source.title;
          if (new URL(source.url, window.location.origin).origin !== window.location.origin) {
            link.target = "_blank";
            link.rel = "noopener noreferrer";
          }
          item.appendChild(link);
          list.appendChild(item);
        }
        message.appendChild(list);
      }

      transcript.appendChild(message);
      transcript.scrollTop = transcript.scrollHeight;
    }

    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        if (!submit.disabled) form.requestSubmit(submit);
      }
    });

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const text = input.value.trim();
      if (!text) return;

      const selectedMode = mode?.value || "auto";
      const requestMessages = selectedMode === "medicine" || selectedMode === "records"
        ? [{ role: "user", content: text }]
        : [...conversation, { role: "user", content: text }];
      addMessage("user", text);
      input.value = "";
      submit.disabled = true;
      if (mode) mode.disabled = true;
      if (newChat) newChat.disabled = true;
      status.textContent = "Thinking…";

      try {
        const response = await fetch(form.dataset.endpoint, {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": csrfToken,
          },
          body: JSON.stringify({ mode: selectedMode, conversation_id: conversationId, messages: requestMessages }),
        });
        if (response.redirected || !(response.headers.get("content-type") || "").includes("application/json")) {
          if (response.redirected || response.status === 401 || response.status === 403) {
            throw new Error("Your session may have expired or access was denied. Refresh or sign in again before retrying.");
          }
          throw new Error("The server returned an unexpected response (HTTP " + response.status + "). Check the server terminal before retrying.");
        }
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || result.answer || "The assistant could not complete that request.");

        if (result.record_mode && mode) { mode.value = "records"; previousMode = "records"; conversation.length = 0; }
        if (selectedMode !== "medicine" && selectedMode !== "records" && !result.record_mode) {
          conversation.push({ role: "user", content: text }, { role: "assistant", content: result.answer });
          while (conversation.length > 8) conversation.splice(0, 2);
        }
        addMessage("assistant", result.answer, result.sources, result.response_engine);
        if (patientStatus && result.record_mode) {
          patientStatus.textContent = result.patient_context_cleared ? "No patient selected for the next task" : result.selected_patient ? "Selected patient: " + result.selected_patient.name + " (" + result.selected_patient.mrn + ")" : "No patient selected";
        }
        status.textContent = result.response_engine === "gemini" ? "Generated by Gemini. Review proposed changes before confirming." : result.response_engine === "database" ? "Local database operation; not an AI-generated reply." : selectedMode === "medicine"
          ? "Medicine questions are handled individually and are not saved."
          : "Conversation is kept only in this page and is not saved.";
      } catch (error) {
        addMessage("assistant", error.message || "The assistant could not complete that request. Please try again.");
        status.textContent = "";
      } finally {
        submit.disabled = false;
        if (mode) mode.disabled = false;
        if (newChat) newChat.disabled = false;
        input.focus();
      }
    });
  }

  document.querySelectorAll("[data-assistant-widget]").forEach(initWidget);

  document.querySelectorAll(".staff-assistant-float").forEach((floatWidget) => {
    const launcher = floatWidget.querySelector(".staff-assistant-launcher");
    const panel = floatWidget.querySelector(".staff-assistant-panel");
    const close = floatWidget.querySelector(".staff-assistant-close");

    launcher?.addEventListener("click", () => {
      const opening = panel.hidden;
      panel.hidden = !opening;
      launcher.setAttribute("aria-expanded", String(opening));
      if (opening) panel.querySelector("[data-assistant-input]")?.focus();
    });

    close?.addEventListener("click", () => {
      panel.hidden = true;
      launcher.setAttribute("aria-expanded", "false");
      launcher.focus();
    });
  });
})();
