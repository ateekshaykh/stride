// Entry point: loads the page's behaviour. core.js goes first because it installs the sign-in
// redirect on fetch() before anything else makes a request.
import './core.js';
import './analyze.js';
import './chat.js';
import './compare.js';
import './dashboard.js';
import './visibility.js';
import './shared.js';
