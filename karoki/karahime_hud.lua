-- Controller-owned overlays and a minimal native seek bar. No media writes.
local mp = require "mp"
local overlay = mp.create_osd_overlay("ass-events")
local timer
local started, travel_seconds, text, text_width, active_label
local language = "zh"
local function localized(chinese, english)
    return language == "en" and english or chinese
end

local function clear()
    if timer then timer:kill(); timer = nil end
    text, active_label = nil, nil
    overlay:remove()
end

local function render()
    if not text or mp.get_property_bool("idle-active", true) then clear(); return end
    local elapsed = mp.get_time() - started
    local width, height = mp.get_osd_size()
    if width <= 0 or height <= 0 then return end
    local canvas_width = 720 * width / height
    -- The leading edge crosses one viewport in a steady, readable interval.
    -- Long titles retain this speed and stay visible until their tail exits.
    local x = canvas_width - canvas_width * elapsed / travel_seconds
    if x + text_width <= 0 then clear(); return end
    overlay.res_x, overlay.res_y = canvas_width, 720
    overlay.data = string.format("{\\q2\\an7\\pos(%.2f,24)\\clip(0,0,%.2f,62)\\fs28\\bord1.5\\shad0\\1c&HFFFFFF&\\3c&H161016&}%s", x, canvas_width, text)
    overlay:update()
end

mp.register_script_message("now-next", function(current, following, duration)
    duration = tonumber(duration)
    if not current or current == "" or not duration or duration <= 0 or duration > 60000
            or mp.get_property_bool("idle-active", true) then clear(); return end
    current = current:gsub("[\r\n]+", " ")
    if following then following = following:gsub("[\r\n]+", " ") end
    local label = localized("当前歌曲：", "Now: ") .. current
    if following and following ~= "" then label = label .. localized("     下一曲：", "     Next: ") .. following end
    -- The Pipeline can keep its 45-second reminder cadence. Do not restart a
    -- long, unchanged title while it is still making its first readable pass.
    if text and active_label == label and travel_seconds == duration / 1000 then return end
    clear()
    active_label = label
    text = mp.command_native({"escape-ass", label})
    -- A conservative UTF-8 width estimate lets the entire title leave the frame.
    text_width = 0
    for character in label:gmatch("[%z\1-\127\194-\244][\128-\191]*") do
        text_width = text_width + (#character == 1 and 16 or 28)
    end
    started, travel_seconds = mp.get_time(), duration / 1000
    render()
    timer = mp.add_periodic_timer(1 / 30, render)
end)

mp.observe_property("idle-active", "bool", function(_, idle) if idle then clear() end end)
mp.register_event("end-file", clear)

local prompt_overlay = mp.create_osd_overlay("ass-events")
local progress_overlay = mp.create_osd_overlay("ass-events")
local idle_prompt, dragging, mouse_inside = false, false, false
local geometry, last_seek_time, last_seek_target
local progress_enabled = false
local input_section = "karahime-progress-input"
local motion_section = "karahime-progress-motion"

local function rectangle(x0, y0, x1, y1, color, alpha)
    return string.format("{\\an7\\pos(0,0)\\bord0\\shad0\\1c&H%s&\\1a&H%s&\\p1}m %.2f %.2f l %.2f %.2f %.2f %.2f %.2f %.2f{\\p0}",
        color, alpha, x0, y0, x1, y0, x1, y1, x0, y1)
end

local function circle(x, y, radius, color, alpha)
    local c = radius * 0.55228475
    return string.format("{\\an7\\pos(0,0)\\bord0\\shad0\\1c&H%s&\\1a&H%s&\\p1}m %.2f %.2f b %.2f %.2f %.2f %.2f %.2f %.2f b %.2f %.2f %.2f %.2f %.2f %.2f b %.2f %.2f %.2f %.2f %.2f %.2f b %.2f %.2f %.2f %.2f %.2f %.2f{\\p0}",
        color, alpha, x + radius, y,
        x + radius, y + c, x + c, y + radius, x, y + radius,
        x - c, y + radius, x - radius, y + c, x - radius, y,
        x - radius, y - c, x - c, y - radius, x, y - radius,
        x + c, y - radius, x + radius, y - c, x + radius, y)
end

local function render_prompt()
    if not idle_prompt or mp.get_property_bool("idle-active", true) then prompt_overlay:remove(); return end
    local width, height = mp.get_osd_size()
    if width <= 0 or height <= 0 then return end
    local canvas_width = 720 * width / height
    local font = math.min(32, math.max(1, (canvas_width - 24) / (language == "en" and 7 or 4)))
    local half = math.min(language == "en" and 110 or 68, math.max(1, (canvas_width - 16) / 2))
    prompt_overlay.res_x, prompt_overlay.res_y = canvas_width, 720
    -- Leave the existing top marquee and command feedback their own rows.
    prompt_overlay.data = rectangle(canvas_width / 2 - half, 130, canvas_width / 2 + half, 178, "181218", "50")
        .. string.format("\n{\\an8\\pos(%.2f,134)\\fs%.2f\\bord1\\shad0\\1c&HFFFFFF&\\1a&H00&\\3c&H181218&}%s", canvas_width / 2, font, localized("请点歌", "Choose a song"))
    prompt_overlay:update()
end

local function clear_progress()
    dragging, geometry = false, nil
    progress_overlay:remove()
    if progress_enabled then
        mp.disable_key_bindings(input_section)
        mp.disable_key_bindings(motion_section)
        progress_enabled = false
    end
end

local function render_progress()
    local duration = mp.get_property_number("duration", 0)
    local position = mp.get_property_number("time-pos", 0)
    local width, height = mp.get_osd_size()
    if mp.get_property_bool("idle-active", true) or duration <= 0 or width <= 0 or height <= 0 then
        clear_progress(); return
    end
    -- OSD and mouse coordinates use framebuffer pixels. Keep the target and
    -- its visible controls the same logical size on Retina and regular displays.
    local scale = mp.get_property_number("display-hidpi-scale", 1)
    if scale <= 0 then scale = 1 end
    local margin = math.min(20 * scale, width / 12)
    geometry = {left = margin, right = width - margin,
                top = math.max(0, height - 44 * scale), bottom = height}
    local mx, my = mp.get_mouse_pos()
    local hovered = mouse_inside and mx >= geometry.left and mx <= geometry.right and my >= geometry.top and my <= height
    local active = hovered or dragging
    local y, thickness = height - 10 * scale, (active and 8 or 6) * scale
    local radius = (active and 8 or 6) * scale
    local fraction = math.max(0, math.min(1, position / duration))
    local right = geometry.left + fraction * (geometry.right - geometry.left)
    progress_overlay.res_x, progress_overlay.res_y = width, height
    progress_overlay.data = rectangle(geometry.left - scale, y - thickness / 2 - scale,
                                     geometry.right + scale, y + thickness / 2 + scale, "181218", "40")
        .. "\n" .. rectangle(geometry.left, y - thickness / 2, geometry.right, y + thickness / 2, "FFFFFF", active and "70" or "90")
        .. "\n" .. rectangle(geometry.left, y - thickness / 2, right, y + thickness / 2, "FFFFFF", "10")
        .. "\n" .. circle(right, y, radius + scale, "181218", "30")
        .. "\n" .. circle(right, y, radius, "FFFFFF", "00")
    if active then
        local target = duration * math.max(0, math.min(1, (mx - geometry.left) / (geometry.right - geometry.left)))
        local label = string.format("%d:%02d", math.floor(target / 60), math.floor(target % 60))
        local inset = math.min(40 * scale, width / 2)
        local x = math.max(inset, math.min(width - inset, mx))
        progress_overlay.data = progress_overlay.data
            .. string.format("\n{\\an2\\pos(%.2f,%.2f)\\fs%.2f\\bord%.2f\\shad0\\1c&HFFFFFF&\\1a&H00&\\3c&H181218&}%s",
                             x, math.max(0, geometry.top - 2 * scale), 16 * scale, 1.5 * scale, label)
    end
    progress_overlay:update()
    if dragging then
        mp.set_mouse_area(0, 0, width, height, input_section)
    else
        mp.set_mouse_area(geometry.left, geometry.top, geometry.right, geometry.bottom, input_section)
    end
    mp.set_mouse_area(0, 0, width, height, motion_section)
    if not progress_enabled then
        mp.enable_key_bindings(motion_section, "allow-vo-dragging+allow-hide-cursor")
        mp.enable_key_bindings(input_section)
        progress_enabled = true
    end
end

local function seek_from_mouse(force)
    if not geometry then return end
    local x = mp.get_mouse_pos()
    local duration = mp.get_property_number("duration", 0)
    if duration <= 0 then return end
    local fraction = math.max(0, math.min(1, (x - geometry.left) / (geometry.right - geometry.left)))
    local target, now = duration * fraction, mp.get_time()
    if force or not last_seek_time or (now - last_seek_time >= 0.05 and math.abs(target - last_seek_target) >= 0.02) then
        mp.commandv("seek", target, "absolute+exact")
        last_seek_time, last_seek_target = now, target
    end
end

mp.set_key_bindings({
    {"MBTN_LEFT", function()
        -- mpv may deliver a single click as a press rather than separate
        -- down/up events (including native IPC-generated mouse input).
        seek_from_mouse(true)
        dragging = false
        render_progress()
    end, function()
        if not geometry then return end
        dragging = true
        seek_from_mouse(true)
        render_progress()
    end},
    {"MBTN_LEFT_DBL", "ignore"},
}, input_section, "force")
mp.set_key_bindings({
    {"mouse_move", function()
        mouse_inside = true
        if dragging then seek_from_mouse(false) end
        render_progress()
    end},
    {"mouse_leave", function()
        mouse_inside, dragging = false, false
        render_progress()
    end},
}, motion_section, "force")

mp.register_script_message("idle-prompt", function(enabled)
    idle_prompt = enabled == "1"
    render_prompt()
end)
mp.observe_property("time-pos", "number", render_progress)
mp.observe_property("duration", "number", render_progress)
mp.observe_property("display-hidpi-scale", "number", render_progress)
mp.observe_property("osd-dimensions", "native", function() render_progress(); render_prompt() end)
mp.observe_property("idle-active", "bool", function(_, idle)
    if idle then idle_prompt = false; prompt_overlay:remove(); clear_progress() end
end)
mp.register_event("start-file", function()
    idle_prompt, dragging, last_seek_target, last_seek_time = false, false, nil, nil
    prompt_overlay:remove()
end)
mp.register_event("end-file", function()
    idle_prompt = false
    prompt_overlay:remove()
    clear_progress()
end)

local no_lyrics_overlay = mp.create_osd_overlay("ass-events")
local no_lyrics_enabled = false

local function render_no_lyrics()
    local position = mp.get_property_number("time-pos")
    local sid = mp.get_property_native("sid")
    local subtitles_selected = sid ~= nil and sid ~= false and sid ~= "no"
    if not no_lyrics_enabled or mp.get_property_bool("idle-active", true)
            or not position or position < 0 or position >= 30
            or not mp.get_property_bool("sub-visibility", true) or subtitles_selected then
        no_lyrics_overlay:remove()
        return
    end
    local width, height = mp.get_osd_size()
    if width <= 0 or height <= 0 then return end
    local canvas_width = 720 * width / height
    no_lyrics_overlay.res_x, no_lyrics_overlay.res_y = canvas_width, 720
    -- Keep this song status clear of the title marquee, feedback and seek bar.
    no_lyrics_overlay.data = string.format(
        "{\\an2\\pos(%.2f,640)\\fs36\\bord1.5\\shad0\\1c&HFFFFFF&\\3c&H161016&}%s", canvas_width / 2, localized("（无歌词）", "(No lyrics)"))
    no_lyrics_overlay:update()
end

local function clear_no_lyrics()
    no_lyrics_enabled = false
    no_lyrics_overlay:remove()
end

mp.register_script_message("no-lyrics", function(enabled)
    no_lyrics_enabled = enabled == "1"
    render_no_lyrics()
end)
mp.observe_property("time-pos", "number", render_no_lyrics)
mp.observe_property("sid", "native", render_no_lyrics)
mp.observe_property("sub-visibility", "bool", render_no_lyrics)
mp.observe_property("osd-dimensions", "native", render_no_lyrics)
mp.observe_property("idle-active", "bool", function(_, idle)
    if idle then clear_no_lyrics() else render_no_lyrics() end
end)
mp.register_event("start-file", clear_no_lyrics)
mp.register_event("end-file", clear_no_lyrics)

mp.register_script_message("language", function(value)
    if value ~= "zh" and value ~= "en" or value == language then return end
    language = value
    clear()
    render_prompt()
    render_no_lyrics()
end)
