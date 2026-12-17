import { gettext } from './i18n.js'
import { navigateWithMessage, showActionMessage } from './action-message.js'
import { request } from './http.js'
import { appUrl } from './urls.js'
import { addPasswordVisibility, checkNewPassword } from './password-policy.js'

const get = id => document.getElementById(id)
const registrationReturn = /^(?:\/share\/[A-Za-z0-9_-]{43}|\/editor\/demo-draft|\/membership\?plan=(?:free|full))$/

const reportTarget = new URLSearchParams(location.hash.slice(1))
if (document.body.dataset.page === 'content_report') history.replaceState(null, '', location.pathname)
const challenge = get('turnstile')

function loadChallenge() {
  if (!challenge || !challenge.hidden) return
  challenge.hidden = false
  challenge.classList.add('cf-turnstile')
  const script = document.createElement('script')
  script.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js'
  script.onerror = () => {
    challenge.hidden = true
    showActionMessage(gettext('Verification unavailable. Please try again later.'))
  }
  document.head.append(script)
}

if (challenge && challenge.dataset.action !== 'login') loadChallenge()

async function authenticate(path, data) {
  if (challenge && (!challenge.hidden || challenge.dataset.action !== 'login')) {
    loadChallenge()
    const token = challenge.querySelector('[name="cf-turnstile-response"]')?.value
    if (!token) throw new Error(gettext('Complete the security check and try again.'))
    data.turnstile_token = token
  }
  try {
    await request(path, 'POST', data)
  } catch (error) {
    if (error.code === 'turnstile' || error.status === 403) loadChallenge()
    throw error
  } finally {
    if (data.turnstile_token) window.turnstile?.reset(challenge)
  }
}

function handleForm(form, action) {
  const submit = form.querySelector('button[type=submit]')
  form.addEventListener('submit', async event => {
    event.preventDefault()
    if (submit.disabled) return
    submit.disabled = true
    try {
      await action()
    } catch (error) {
      showActionMessage(error.message)
    } finally {
      submit.disabled = false
    }
  })
  submit.disabled = false
}

function setupCredentials(registering) {
  const form = get('auth-form')
  const password = get('password')
  const hidePassword = addPasswordVisibility(password)
  password.addEventListener('input', () => password.setCustomValidity(''))
  handleForm(form, async () => {
    const identifier = get('username').value.trim()
    const next = form.dataset.next
    if (!registering) {
      await authenticate('login', { identifier, password: password.value })
      location.replace(appUrl(next || 'editor'))
      return
    }
    if (!checkNewPassword(password)) return
    const share = next.replace(/\/present$/, '')
    const returnTo = registrationReturn.test(share) ? share : ''
    await authenticate('register', {
      username: identifier, email: get('registration-email').value.trim(), password: password.value, return_to: returnTo,
    })
    password.value = ''
    hidePassword()
    showActionMessage(
      gettext('Check your email for the confirmation link and six-digit code. You have 30 minutes to confirm your account.'),
      () => location.replace(get('registration-sign-in').href),
    )
  })
}

function setupEmailConfirmation() {
  const form = get('email-confirmation-form')
  const code = get('email-confirmation-code')
  handleForm(form, async () => {
    const result = await request('confirm-email', 'POST', { token: form.dataset.token, code: code.value })
    form.reset()
    if (result.registered) {
      const returnTo = registrationReturn.test(result.return_to) ? result.return_to : ''
      const choosePlan = result.tier !== 'full' && !returnTo.startsWith('/membership?')
      const url = appUrl(choosePlan ? 'membership' : returnTo || 'editor')
      if (choosePlan && returnTo) url.searchParams.set('next', returnTo)
      navigateWithMessage(url, gettext('Email confirmed. Your account is ready.'))
    } else {
      form.hidden = true
      showActionMessage(gettext('Email confirmed. You can now sign in with your new address.'))
    }
  })
}

function setupPasswordReset() {
  const form = get('password-reset-form')
  const password = get('reset-new-password')
  const hidePassword = addPasswordVisibility(password, gettext('new password'))
  password.addEventListener('input', () => password.setCustomValidity(''))
  handleForm(form, async () => {
    if (!checkNewPassword(password)) return
    await request('reset-password', 'POST', { token: form.dataset.token, new_password: password.value })
    form.reset()
    hidePassword()
    form.hidden = true
    showActionMessage(gettext('Password reset. Sign in with your new password.'))
  })
}

switch (document.body.dataset.page) {
  case 'login':
  case 'register':
    setupCredentials(document.body.dataset.page === 'register')
    break
  case 'content_report': {
    const form = get('content-report')
    if (!reportTarget.has('token') && !reportTarget.has('plan') && !reportTarget.has('drill')) {
      form.hidden = true
      get('report-missing').hidden = false
      break
    }
    handleForm(form, async () => {
      await authenticate('content-reports', {
        token: reportTarget.get('token'), owner: reportTarget.get('owner'),
        drill: reportTarget.get('drill'), plan: reportTarget.get('plan'), group: reportTarget.get('group'),
        reason: form.elements.reason.value.trim(),
      })
      form.reset()
      form.hidden = true
      get('report-received').hidden = false
      get('report-received').focus()
    })
    break
  }
  case 'security_report': {
    const form = get('security-report')
    handleForm(form, async () => {
      const fields = form.elements
      await authenticate('security-reports', {
        category: fields.category.value, email: fields.email.value.trim() || null,
        description: fields.description.value.trim(), steps: fields.steps.value.trim(),
      })
      form.reset()
      form.hidden = true
      get('report-received').hidden = false
      get('report-received').focus()
    })
    break
  }
  case 'forgot_password':
    handleForm(get('forgot-password-form'), async () => {
      await authenticate('forgot-password', { email: get('reset-email').value.trim() })
      showActionMessage(gettext('If an account uses that email address, you’ll receive a password reset link.'))
    })
    break
  case 'confirm_email':
    setupEmailConfirmation()
    break
  case 'reset_password':
    setupPasswordReset()
    break
}
