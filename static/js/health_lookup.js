(() => {
  const form = document.getElementById("health-lookup-form");
  if (!form) return;

  const typeInput = document.getElementById("health-lookup-type");
  const topicInput = document.getElementById("health-lookup-topic");
  const submit = document.getElementById("health-lookup-submit");
  const status = document.getElementById("health-lookup-status");
  const result = document.getElementById("health-lookup-result");
  const csrfToken = form.querySelector("[name=csrfmiddlewaretoken]").value;

  function showResult(topic, topicType, answer, sources) {
    const article = document.createElement("article");
    article.className = "health-lookup-result-card";

    const header = document.createElement("header");
    header.className = "health-lookup-result-header";
    const label = document.createElement("span");
    label.textContent = `${topicType} · General information`;
    const heading = document.createElement("h2");
    heading.textContent = topic;
    header.append(label, heading);
    article.appendChild(header);

    const copy = document.createElement("p");
    copy.className = "health-lookup-answer";
    copy.textContent = answer;
    article.appendChild(copy);

    const sourceHeading = document.createElement("h3");
    sourceHeading.className = "health-lookup-sources-heading";
    sourceHeading.textContent = "Trusted sources";
    article.appendChild(sourceHeading);

    const sourceList = document.createElement("ul");
    sourceList.className = "health-lookup-sources";
    for (const source of sources) {
      if (typeof source.title !== "string" || typeof source.url !== "string") continue;
      let url;
      try {
        url = new URL(source.url);
      } catch {
        continue;
      }
      if (url.protocol !== "https:") continue;

      const item = document.createElement("li");
      const link = document.createElement("a");
      link.href = url.href;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = source.title;
      item.appendChild(link);
      sourceList.appendChild(item);
    }
    if (sourceList.childElementCount) article.appendChild(sourceList);

    result.replaceChildren(article);
    result.hidden = false;
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const topic = topicInput.value.trim();
    if (!topic) return;

    result.replaceChildren();
    result.hidden = true;
    submit.disabled = true;
    status.textContent = "Searching trusted sources…";

    try {
      const response = await fetch(form.dataset.endpoint, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrfToken,
        },
        body: JSON.stringify({ topic_type: typeInput.value, topic }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "Health topic lookup could not complete.");
      if (typeof data.answer !== "string" || !Array.isArray(data.sources)) {
        throw new Error("Health topic lookup returned an incomplete answer.");
      }

      const topicType = typeInput.options[typeInput.selectedIndex].text;
      showResult(topic, topicType, data.answer, data.sources);
      status.textContent = "Review the linked sources. This answer is not medical advice.";
    } catch (error) {
      status.textContent = error.message || "Health topic lookup could not complete. Please try again.";
    } finally {
      submit.disabled = false;
      topicInput.focus();
    }
  });
})();
