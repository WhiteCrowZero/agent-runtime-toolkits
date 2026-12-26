// Only resolve exact frame names in the active run. Never load a URL from archive text.
const framePath = /(?:^|\/)media\/frame_[0-9]{6}\.png$/
const inlineImage = /^data:image\/(png|jpeg|webp);base64,[a-z0-9+/=]+$/i
const preview = $('#preview')
const frameUrls = new Map()
const frameGroups = new Map()
let observations = [], requestFrames = [], gallery = [], frameIndex = 0

function releaseFrames() {
  if (preview.open) preview.close()
  for (const url of frameUrls.values()) URL.revokeObjectURL(url)
  $('#frameView').replaceChildren()
  frameUrls.clear()
  frameGroups.clear()
  observations = []
  requestFrames = []
  gallery = []
}

function imageSources(value, out = []) {
  if (typeof value === 'string' && inlineImage.test(value)) out.push(value)
  else if (value && typeof value === 'object') {
    if (typeof value.image_ref === 'string') out.push(value.image_ref)
    else if (value.type === 'image' && value.data) imageSources('data:' + value.mimeType + ';base64,' + value.data, out)
    else for (const child of Object.values(value)) imageSources(child, out)
  }
  return out
}

function indexFrames(d) {
  releaseFrames()
  function add(row, value, title, list, feedback = '') {
    const start = list.length
    for (const source of imageSources(value)) list.push({ source, title, feedback, index: list.length, model: list === requestFrames })
    if (list.length > start) frameGroups.set(row, list.slice(start))
  }
  add(d.task, d.task.image, '初始场景', observations)
  d.t.forEach((x, i) => add(x, x.observation, '动作 ' + (i + 1) + ' · ' + x.action, observations, x.observation?.feedback))
  d.q.forEach((x, i) => add(x, x.input?.messages, '模型输入 · 请求 #' + (i + 1), requestFrames))
}

function frameSrc(source) {
  if (inlineImage.test(source)) return source
  if (!/^media\/frame_[0-9]{6}\.png$/.test(source)) return ''
  const file = batch.rows[state.run].files.get(source)
  if (!file) return ''
  if (file.png) return /^[a-z0-9+/=]+$/i.test(file.png) ? 'data:image/png;base64,' + file.png : ''
  if (!(file instanceof Blob)) return ''
  if (!frameUrls.has(source)) frameUrls.set(source, URL.createObjectURL(file))
  return frameUrls.get(source)
}

function frameImage(frame) {
  const src = frameSrc(frame.source)
  return src ? '<img loading="lazy" alt="' + esc(frame.title) + '" src="' + src + '">' :
    '<span class="missingFrame">未找到图片 · ' + esc(frame.source) + '</span>'
}

function thumbnail(frame) {
  return btn(frameImage(frame) + '<span>' + esc(frame.title) + '</span>',
    frame.model ? 'requestFrame' : 'preview', frame.index, 'thumbnail')
}

function thumbnails(row) {
  const frames = frameGroups.get(row)
  return frames ? '<div class="frames">' + frames.map(thumbnail).join('') + '</div>' : ''
}

function filmstrip() {
  if (!observations.length) return ''
  return panel('环境画面 · ' + observations.length,
    hint('按动作顺序排列。点击图片放大，用左右键查看相邻画面与反馈。') +
    '<div class="frames">' + observations.map(thumbnail).join('') + '</div>')
}

async function loadFrames(r) {
  const sources = uniq([...observations, ...requestFrames].map((x) => x.source))
    .filter((s) => /^media\/frame_[0-9]{6}\.png$/.test(s) && !r.files.has(s))
  await pool(sources, async (source) => {
    try {
      const file = await runFile(r, source)
      if (file) r.files.set(source, file)
    } catch {
      r.issues.push(source + ' 无法访问')
    }
  })
}

function previewFrame(index) {
  if (index < 0 || index >= gallery.length) return
  frameIndex = index
  const frame = gallery[index]
  $('#frameTitle').textContent = frame.title
  $('#frameView').innerHTML = frameImage(frame) + '<p>' + esc(frame.feedback || '') + '</p>'
  $('#framePosition').textContent = (index + 1) + ' / ' + gallery.length
  $('#preview [data-act="previous"]').disabled = index === 0
  $('#preview [data-act="next"]').disabled = index === gallery.length - 1
  if (!preview.open) preview.showModal()
}
