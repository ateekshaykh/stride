const form = document.getElementById('myForm');
const resultDiv = document.getElementById('result');

form.addEventListener('submit', async function (event) {
  event.preventDefault();

  const formData = new FormData(form);
  const url = formData.get('param_name');

  resultDiv.innerHTML = 'Analyzing...';

  try {
    const response = await fetch('/analyze', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({ param_name: url })
    });

    const data = await response.json();

    if (!response.ok) {
      resultDiv.innerHTML = `<p class="error">${data.error || `Error: ${response.status}`}</p>`;
      return;
    }

    resultDiv.innerHTML = `<p>Page load time: ${data.loadTime.toFixed(2)}s</p>`;

    if (data.slowResources && data.slowResources.length > 0) {
      data.slowResources.forEach(resource => {
        const resourceContainer = document.createElement('div');
        resourceContainer.className = 'resource-container';

        const loadTimeParagraph = document.createElement('p');
        loadTimeParagraph.className = 'load-time';
        loadTimeParagraph.textContent = `${resource.url} — ${resource.loadTime.toFixed(2)}s`;

        resourceContainer.appendChild(loadTimeParagraph);
        resultDiv.appendChild(resourceContainer);
      });
    } else {
      resultDiv.innerHTML += '<p>No slow resources found.</p>';
    }
  } catch (error) {
    resultDiv.innerHTML = `<p class="error">Error: ${error}</p>`;
  }
});
