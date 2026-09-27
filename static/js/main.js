const form = document.getElementById('myForm');
const resultDiv = document.getElementById('result');

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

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

    const headers = data.headers || {};
    const vitals = data.coreWebVitals || {};
    const pagespeed = data.pagespeed;
    const fieldMetrics = (pagespeed && pagespeed.fieldMetrics) || {};

    let pagespeedHtml = '<p>PageSpeed Insights: not configured (no PAGESPEED_API_KEY set)</p>';
    if (pagespeed) {
      pagespeedHtml = `
        <p>PageSpeed performance score: ${pagespeed.performanceScore != null ? pagespeed.performanceScore + '/100' : 'unavailable'}</p>
        <p>Real-user LCP: ${fieldMetrics.lcp != null ? fieldMetrics.lcp + 'ms' : 'no field data'}</p>
        <p>Real-user CLS: ${fieldMetrics.cls != null ? fieldMetrics.cls : 'no field data'}</p>
        <p>Real-user INP: ${fieldMetrics.inp != null ? fieldMetrics.inp + 'ms' : 'no field data'}</p>
      `;
    }

    resultDiv.innerHTML = `
      <p>Time to first byte: ${data.ttfb.toFixed(2)}s</p>
      <p>Total load time: ${data.loadTime.toFixed(2)}s</p>
      <p>Page weight: ${formatBytes(data.pageWeight)}</p>
      <p>Total weight (page + resources): ${formatBytes(data.totalWeight)}</p>
      <p>Requests made: ${data.requestCount}</p>
      <p>Cache-Control: ${headers.cacheControl || 'not set'}</p>
      <p>Content-Encoding: ${headers.contentEncoding || 'not set'}</p>
      <p>Largest Contentful Paint (lab): ${vitals.lcp != null ? vitals.lcp.toFixed(0) + 'ms' : 'unavailable'}</p>
      <p>Cumulative Layout Shift (lab): ${vitals.cls != null ? vitals.cls.toFixed(3) : 'unavailable'}</p>
      <p>Interaction to Next Paint (lab, simulated): ${vitals.inp != null ? vitals.inp.toFixed(0) + 'ms' : 'unavailable'}</p>
      ${pagespeedHtml}
    `;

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
