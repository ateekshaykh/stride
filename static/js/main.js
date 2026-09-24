const form = document.getElementById('urlForm');
const resultDiv = document.getElementById('result');

form.addEventListener('submit', async function(event) {
 
  const url = document.getElementById('urlInput').textContent;


  // Get the form data
  const formData = new FormData(form);
  const param = formData.get('param_name');

//   const url = 'https://example.com/api';

  try {
    // Make the POST request
    const response = await fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({
        param_name: param
      })
    });

    if (response.ok) {
      console.log('Request successful!');
      const responseData = await response.json();
      console.log('Response:', responseData);
    } else {
      console.log('Error:', response.status);
    }
  } catch (error) {
    console.error('Error:', error);
  }
});
