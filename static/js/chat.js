import { icon, spinnerHTML } from './icons.js';
import { renderMarkdown } from './markdown.js';
import { errorText, escapeHtml, setFormBusy } from './util.js';

const chatForm = document.getElementById('chatForm');
const chatMessagesDiv = document.getElementById('chatMessages');
const chatHistory = [];

function appendChatBubble(role, text) {
  const empty = chatMessagesDiv.querySelector('.chat-empty');
  if (empty) empty.remove();

  const bubble = document.createElement('div');
  bubble.className = `chat-bubble chat-bubble-${role}`;
  bubble.textContent = text;
  chatMessagesDiv.appendChild(bubble);
  chatMessagesDiv.scrollTop = chatMessagesDiv.scrollHeight;
  return bubble;
}

document.querySelectorAll('.ask-suggestions button').forEach(button => {
  button.addEventListener('click', () => {
    if (chatForm.querySelector('button[type="submit"]').disabled) return;  // still answering the last one
    document.getElementById('chatQuestion').value = button.textContent;
    chatForm.requestSubmit();
  });
});

chatForm.addEventListener('submit', async function (event) {
  event.preventDefault();
  const questionInput = document.getElementById('chatQuestion');
  const question = questionInput.value.trim();
  if (!question) return;

  appendChatBubble('user', question);
  questionInput.value = '';
  const pendingBubble = appendChatBubble('assistant', '');
  pendingBubble.classList.add('chat-bubble-pending');
  pendingBubble.innerHTML = `${spinnerHTML(14)}<span>Thinking...</span>`;
  setFormBusy(chatForm, true);

  try {
    const response = await fetch('/ask', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question, history: chatHistory, reportUrl: document.getElementById('result').dataset.reportUrl || '' })
    });
    const data = await response.json();

    if (!response.ok) {
      pendingBubble.className = 'chat-bubble chat-bubble-error';
      pendingBubble.innerHTML = `${icon('warning-circle')}<span>${escapeHtml(data.error || `Error: ${response.status}`)}</span>`;
      return;
    }

    pendingBubble.className = 'chat-bubble chat-bubble-assistant markdown';
    pendingBubble.innerHTML = renderMarkdown(data.answer);
    chatHistory.push({ role: 'user', content: question });
    chatHistory.push({ role: 'assistant', content: data.answer });
  } catch (error) {
    pendingBubble.className = 'chat-bubble chat-bubble-error';
    pendingBubble.innerHTML = `${icon('warning-circle')}<span>${escapeHtml(errorText(error))}</span>`;
  } finally {
    setFormBusy(chatForm, false);
  }
});
