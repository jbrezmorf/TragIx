local layout = {}
local report = assert(io.open('layout-pages.tsv', 'w'))
local hlist, vlist, glue, kern = node.id('hlist'), node.id('vlist'), node.id('glue'), node.id('kern')
local song_attr = token.create('layoutsongattr').index
local header_attr = token.create('layoutheaderattr').index
local line_numbers = {}

local function literal(data)
  local item = node.new('whatsit', 'pdf_literal')
  item.mode = 1 -- Enter page mode, closing any PDF text object.
  item.data = data
  return item
end

function layout.place(register, printed, top, page_height, margin)
  local page = status.total_pages + 1
  local box = tex.box[register]
  local lines = {}
  local y = 0
  local heading_bottom = 0
  for item in node.traverse(box.list) do
    if item.id == hlist or item.id == vlist then
      local song = node.has_attribute(item, song_attr)
      local height = item.height + item.depth
      if song and height > 0 then
        local line = lines[#lines]
        local header = node.has_attribute(item, header_attr) == 1
        -- Keep the title and its first lyric line together at the gutter.
        if not line or line.song ~= song or not line.header then
          local number = (line_numbers[song] or 0) + 1
          line_numbers[song] = number
          line = {song = song, number = number, first = item, top = y}
          lines[#lines + 1] = line
        end
        line.header = header
        line.last = item
        line.bottom = y + height
      elseif not song and #lines == 0 and height > 0 then
        heading_bottom = y + height
      end
      y = y + height
    elseif item.id == glue then
      y = y + node.effective_glue(item, box)
    elseif item.id == kern then
      y = y + item.kern
    end
  end
  report:write(string.format('page\t%d\t%d\t%.8f\t%.8f\t%.8f\t%d\n', page, printed,
    (top + heading_bottom) / page_height, (top + box.height + box.depth) / page_height,
    margin / tex.sp('1mm'), heading_bottom > 0 and 1 or 0))
  local head = box.list
  for _, line in ipairs(lines) do
    report:write(string.format('line\t%d\t%d\t%.8f\t%.8f\n', line.song, line.number,
      (top + line.top) / page_height, (top + line.bottom) / page_height))
    local name = '/TragixSong' .. line.song .. 'Line' .. line.number
    head = node.insert_before(head, line.first, literal(name .. ' BMC'))
    head = node.insert_after(head, line.last, literal('EMC % TragixSongEnd'))
  end
  box.list = head
end

function layout.finish()
  report:close()
end

return layout
