import { languages } from './drill-languages.js'
import { activityThumbnail, rinkWidth, rinkHeight } from './drawing.js'
import { request } from './http.js'
import { gettext, ngettext } from './i18n.js'
import { renderMarkdown } from './markdown.js'

export function setupDrillGeneration(readEditor, readTexts, apply) {
  const get = id => document.getElementById(id)
  const open = get('open-ai-drill')
  if (!open) return
  const dialog = get('ai-drill-dialog')
  const form = get('ai-drill-form')
  if (!form) {
    open.addEventListener('click', () => dialog.showModal())
    return
  }

  const prompt = get('ai-drill-prompt')
  const imageInput = get('ai-drill-image')
  const attachImage = get('ai-drill-attach-image')
  const imagePreview = get('ai-drill-image-preview')
  const uploadedImage = get('ai-drill-uploaded-image')
  const removeImage = get('ai-drill-remove-image')
  const reviewImage = get('ai-drill-review-image')
  const reference = get('ai-drill-reference')
  const status = get('ai-drill-status')
  const review = get('ai-drill-review')
  const previewTitle = get('ai-drill-preview-title')
  const generate = get('ai-drill-generate')
  const applyButton = get('ai-drill-apply')
  const showPreview = get('ai-drill-show-preview')
  const descriptionOnly = get('ai-drill-description-only')
  const mode = get('ai-drill-languages')
  const { diagram, description, translation } = review.elements
  let translated
  let textsBaseline
  let translating = false
  let draft
  let editorBaseline
  let contextVersion = 0
  let image
  let imageUrl
  let reviewedImageUrl
  let generating = false
  let checking = false
  let generationState = 'available'
  let retryAt = 0
  let countdown
  const groups = [['title'], ['description'], ['layout', 'items'], ['min_level', 'max_level']]

  function currentDraft(editor = readEditor()) {
    if (!draft || translating) return editor.title.trim() || editor.description.trim() || editor.items.length ? editor : null
    const latest = { ...draft }
    for (const group of groups) {
      if (group.some(field => JSON.stringify(editor[field]) !== JSON.stringify(editorBaseline[field]))) {
        for (const field of group) latest[field] = editor[field]
      }
    }
    return latest
  }

  function setStatus(message = '', state = '') {
    status.dataset.state = state
    status.textContent = message
  }

  function updateAvailability() {
    clearTimeout(countdown)
    const seconds = Math.max(0, Math.ceil((retryAt - Date.now()) / 1000))
    if (generationState === 'rate_limit' && !seconds) {
      generationState = 'available'
      setStatus()
    }
    generate.disabled = generating || checking || generationState !== 'available'
    if (generationState === 'quota') {
      setStatus(gettext('AI generation is paused. Check your OpenAI credits or spending limit.'), 'error')
    } else if (generationState === 'unconfigured') {
      setStatus(gettext('AI drill generation is not configured.'), 'error')
    } else if (generationState === 'rate_limit') {
      setStatus(ngettext('Try again in %(count)d second.', 'Try again in %(count)d seconds.', seconds), 'waiting')
      countdown = setTimeout(updateAvailability, Math.min(1000, retryAt - Date.now()))
    }
  }

  function setAvailability(state, retryAfter = 0) {
    if (state === 'available' && generationState !== 'available') setStatus()
    generationState = state
    retryAt = Date.now() + retryAfter * 1000
    updateAvailability()
  }

  function updateImage(file) {
    if (file && file.size > 8 * 1024 * 1024) {
      setStatus(gettext('The reference image must be 8 MB or smaller.'), 'error')
      return
    }
    if (file?.type && !['image/png', 'image/jpeg', 'image/webp'].includes(file.type)) {
      setStatus(gettext('Choose a PNG, JPEG or WebP reference image.'), 'error')
      return
    }
    if (imageUrl && imageUrl !== reviewedImageUrl) URL.revokeObjectURL(imageUrl)
    image = file
    imageUrl = image ? URL.createObjectURL(image) : undefined
    imagePreview.hidden = !imageUrl
    if (imageUrl) uploadedImage.src = imageUrl
    else uploadedImage.removeAttribute('src')
    if (generationState === 'available') setStatus()
  }

  attachImage.addEventListener('click', () => imageInput.click())
  imageInput.addEventListener('change', () => {
    const file = imageInput.files[0]
    if (!file) return
    updateImage(file)
    imageInput.value = ''
  })
  prompt.addEventListener('paste', event => {
    if (generating || !event.clipboardData) return
    const file = [...event.clipboardData.items]
      .find(item => item.kind === 'file' && item.type.startsWith('image/'))?.getAsFile()
      ?? [...event.clipboardData.files].find(item => item.type.startsWith('image/'))
    if (!file) return
    event.preventDefault()
    updateImage(file)
  })
  removeImage.addEventListener('click', () => {
    updateImage()
    prompt.focus()
  })

  function updateMode() {
    const translate = Object.hasOwn(languages, mode.value)
    get('ai-generation-settings').hidden = translate
    const revising = !!currentDraft()
    get('ai-drill-revision-options').hidden = !revising
    get('ai-drill-generate-label').textContent = translate ? gettext('Translate description')
      : revising ? gettext('Improve drill') : gettext('Generate drill')
    if (!revising) descriptionOnly.checked = false
    if (!generating && generationState === 'available') setStatus()
  }

  mode.addEventListener('change', updateMode)

  function refreshModes() {
    const previous = mode.value
    const active = get('drill-language').value
    mode.replaceChildren(new Option(languages[active], 'single'), new Option(gettext('French and English'), 'both'))
    for (const [code, text] of Object.entries(readTexts())) {
      if (!text.description.trim()) continue
      const target = code === 'fr' ? 'en' : 'fr'
      mode.add(new Option(gettext('Translate %(source)s → %(target)s', {
        source: languages[code], target: languages[target],
      }), code))
    }
    if ([...mode.options].some(option => option.value === previous)) mode.value = previous
    updateMode()
  }

  function showReview(visible) {
    form.hidden = get('ai-drill-prompt-actions').hidden = visible
    review.hidden = get('ai-drill-review-actions').hidden = !visible
    showPreview.hidden = !draft
    if (!visible && dialog.open) refreshModes()
    setStatus()
    if (!visible) updateAvailability()
    if (!dialog.open) return
    dialog.querySelector('.ai-drill-body').scrollTop = 0
    const focusTarget = visible ? previewTitle : get('ai-generation-settings').hidden ? mode : prompt
    focusTarget.focus({ preventScroll: true })
  }

  open.addEventListener('click', async () => {
    dialog.showModal()
    const changed = draft && (JSON.stringify(readEditor()) !== JSON.stringify(editorBaseline)
      || JSON.stringify(readTexts()) !== JSON.stringify(textsBaseline))
    if (changed && translated) draft = translated = undefined
    showReview(!review.hidden && !changed)
    if (generating || checking) return
    checking = true
    updateAvailability()
    try {
      const { state, retry_after: retryAfter } = await request('admin/drills/generation-status')
      setAvailability(state, retryAfter)
    } catch {
      // The generation endpoint still enforces the server-side pause.
    } finally {
      checking = false
      updateAvailability()
    }
  })
  get('ai-drill-edit-prompt').addEventListener('click', () => showReview(false))
  showPreview.addEventListener('click', () => showReview(true))
  function updateApply() {
    applyButton.disabled = !diagram.checked && !description.checked && !translation.checked
  }
  review.addEventListener('change', updateApply)
  form.addEventListener('submit', async event => {
    event.preventDefault()
    if (generate.disabled) return
    const text = prompt.value.trim()
    const editor = readEditor()
    const latest = currentDraft(editor)
    const texts = readTexts()
    const translate = Object.hasOwn(languages, mode.value)
    const bilingual = mode.value === 'both'
    const scope = translate ? 'translate' : latest && descriptionOnly.checked ? 'description' : 'all'
    const version = contextVersion
    if (!translate && (!image || scope === 'description') && text.length < (latest ? 1 : 8)) {
      setStatus(latest ? gettext('Describe what you want to change.') :
        gettext('Upload an image or describe the drill in at least eight characters.'), 'error')
      prompt.focus()
      return
    }
    const language = translate ? mode.value : get('drill-language').value
    let body = { prompt: text, language, bilingual }
    if (translate) {
      body = { language, scope, draft: { ...editor, ...texts[language] } }
    } else if (latest) Object.assign(body, { draft: latest, scope })
    if (image && !translate) {
      body = new FormData()
      body.append('prompt', text)
      body.append('language', language)
      body.append('bilingual', String(bilingual))
      body.append('image', image)
      if (latest) {
        body.append('draft', JSON.stringify(latest))
        body.append('scope', scope)
      }
    }
    generating = mode.disabled = prompt.disabled = attachImage.disabled = removeImage.disabled = showPreview.disabled = descriptionOnly.disabled = true
    updateAvailability()
    setStatus(translate ? gettext('Translating description…') : gettext('Generating drill…'), 'loading')
    try {
      const { drill: result } = await request('admin/drills/generate', 'POST', body)
      if (version !== contextVersion) return
      if (JSON.stringify(readTexts()) !== JSON.stringify(texts) || JSON.stringify(readEditor()) !== JSON.stringify(editor)) {
        setStatus(gettext('The drill changed. Generate a new preview.'), 'error')
        return
      }
      const { translation: proposed, ...drill } = result
      translated = proposed
      translating = translate
      textsBaseline = texts
      get('ai-drill-description').lang = language
      get('ai-drill-description-title').textContent = languages[language]
      get('ai-description-label').textContent = languages[language]
      get('ai-translation-preview').hidden = get('ai-translation-choice').hidden = !translated
      translation.disabled = !translated
      translation.checked = false
      if (translated) {
        const target = translated.language
        const existing = texts[target]
        const label = languages[target]
        get('ai-translation-title').textContent = label + ' · ' + (existing?.title.trim() || translated.title)
        get('ai-translation-description').lang = target
        renderMarkdown(translated.description, get('ai-translation-description'))
        const replacing = !!existing?.description.trim()
        get('ai-translation-label').textContent = replacing ? gettext('Replace %(language)s', { language: label }) : label
        translation.checked = !replacing
      }
      get('ai-drill-diagram').replaceChildren(activityThumbnail(drill, rinkWidth(drill.layout), rinkHeight(drill.layout)))
      renderMarkdown(drill.description, get('ai-drill-description'))
      if (reviewedImageUrl && reviewedImageUrl !== imageUrl) URL.revokeObjectURL(reviewedImageUrl)
      reviewedImageUrl = translate ? undefined : imageUrl
      reference.hidden = !reviewedImageUrl
      reference.open = false
      if (reviewedImageUrl) reviewImage.src = reviewedImageUrl
      else reviewImage.removeAttribute('src')
      draft = drill
      editorBaseline = editor
      previewTitle.textContent = drill.title
      diagram.disabled = scope !== 'all'
      diagram.checked = !diagram.disabled
      description.disabled = translate
      description.checked = !translate
      updateApply()
      showReview(true)
    } catch (error) {
      if (version !== contextVersion && error.code !== 'rate_limit' && error.code !== 'quota') return
      if (error.code === 'rate_limit' || error.code === 'quota') {
        setAvailability(error.code, error.retryAfter)
      } else {
        setStatus(error.message, 'error')
      }
    } finally {
      generating = mode.disabled = prompt.disabled = attachImage.disabled = removeImage.disabled = showPreview.disabled = descriptionOnly.disabled = false
      updateAvailability()
    }
  })
  review.addEventListener('submit', event => {
    event.preventDefault()
    if (!draft || applyButton.disabled) return
    if (!apply(draft, {
      diagram: diagram.checked, description: description.checked,
      translation: translation.checked ? translated : undefined,
    })) return
    mode.value = 'single'
    draft = editorBaseline = translated = textsBaseline = undefined
    translating = false
    showReview(false)
    dialog.close()
  })

  return () => {
    contextVersion++
    mode.value = 'single'
    draft = editorBaseline = translated = textsBaseline = undefined
    translating = false
    prompt.value = ''
    updateImage()
    if (reviewedImageUrl) URL.revokeObjectURL(reviewedImageUrl)
    reviewedImageUrl = undefined
    reviewImage.removeAttribute('src')
    reference.hidden = true
    showReview(false)
  }
}
