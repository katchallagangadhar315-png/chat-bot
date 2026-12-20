/* Web Speech API: Voice Input (Speech-to-Text) and Read-Aloud (Text-to-Speech) */

import { showToast } from "./api.js";

const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;

export function createVoiceInputController({ button, textarea, onTranscript }) {
  if (!SpeechRecognition) {
    button.title = "Voice input is not supported in this browser";
    button.addEventListener("click", () => {
      showToast("Voice input requires a browser supporting the Web Speech API (Chrome/Edge).", "warning");
    });
    return { stop: () => {} };
  }

  const recognition = new SpeechRecognition();
  recognition.continuous = false;
  recognition.interimResults = true;
  recognition.lang = navigator.language || "en-US";

  let listening = false;
  let baseText = "";

  recognition.onstart = () => {
    listening = true;
    baseText = textarea.value.trim();
    button.classList.add("recording");
    button.setAttribute("aria-pressed", "true");
    button.title = "Listening... Click to stop";
  };

  recognition.onresult = (event) => {
    let transcript = "";
    for (let i = 0; i < event.results.length; i += 1) {
      transcript += event.results[i][0].transcript;
    }
    const combined = baseText ? `${baseText} ${transcript.trim()}` : transcript.trim();
    textarea.value = combined;
    if (onTranscript) onTranscript(combined);
  };

  recognition.onerror = (event) => {
    if (event.error !== "aborted") {
      showToast(`Voice recognition error: ${event.error}`, "error");
    }
  };

  recognition.onend = () => {
    listening = false;
    button.classList.remove("recording");
    button.setAttribute("aria-pressed", "false");
    button.title = "Voice input";
  };

  button.addEventListener("click", () => {
    if (listening) {
      recognition.stop();
    } else {
      try {
        recognition.start();
      } catch {
        recognition.stop();
      }
    }
  });

  return {
    stop: () => {
      if (listening) recognition.stop();
    },
  };
}

let activeReadButton = null;

export function toggleSpeakText(text, button) {
  if (!("speechSynthesis" in window)) {
    showToast("Read-aloud is not supported in this browser.", "warning");
    return;
  }

  const wasActive = activeReadButton === button && window.speechSynthesis.speaking;
  window.speechSynthesis.cancel();
  if (activeReadButton) {
    activeReadButton.textContent = "Listen";
    activeReadButton = null;
  }

  if (wasActive) return;

  const utterance = new SpeechSynthesisUtterance(text);
  utterance.rate = 1.0;
  activeReadButton = button;
  button.textContent = "Stop audio";

  utterance.onend = () => {
    if (activeReadButton === button) {
      button.textContent = "Listen";
      activeReadButton = null;
    }
  };
  utterance.onerror = () => {
    if (activeReadButton === button) {
      button.textContent = "Listen";
      activeReadButton = null;
    }
  };

  window.speechSynthesis.speak(utterance);
}
