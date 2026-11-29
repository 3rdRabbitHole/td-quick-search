"""
Quick Search - a minimal operator search/create popup for TouchDesigner.

Ctrl+Tab in a network editor opens a one-line search bar at the mouse.
Type 2+ characters to list matching operators. Up/Down picks a name,
Left/Right (or Tab / Shift+Tab) picks a family, Enter places the node
at the position the mouse had when the popup was opened.

Shift+Tab opens it in connect mode: the new operator is wired to the
current operator and placed to its right.
"""

import ctypes
import sys

IS_MAC = sys.platform == 'darwin'

FAMILIES = ['COMP', 'TOP', 'CHOP', 'SOP', 'POP', 'MAT', 'DAT']
MAX_ROWS = 8
MIN_CHARS = 2

WIDTH = 364
SEARCH_H = 32
TAGS_H = 24
ROW_H = 24

BG_ROW = (0.13, 0.13, 0.13)
BG_ROW_SEL = (0.22, 0.34, 0.52)
TAG_DIM_BG = (0.13, 0.13, 0.13)
TAG_DIM_FONT = (0.36, 0.36, 0.36)
FALLBACK_COLOR = (0.35, 0.35, 0.35)

VK_SHIFT = 0x10
PLACEHOLDER = 'Search operators...'

# Connect mode puts the new operator beside its source. 70 is the gap the
# native OP Create dialog leaves when it chains operators (200 unit steps for
# 130 unit wide nodes).
GAP_X = 70
GAP_Y = 40


# The mouse position and the Shift key are read from the operating system:
# TouchDesigner's own mouse values lag behind, and the popup must open where
# the mouse is right now.
if IS_MAC:
	from ctypes import util

	class _CGPoint(ctypes.Structure):
		_fields_ = [('x', ctypes.c_double), ('y', ctypes.c_double)]

	class _CGRect(ctypes.Structure):
		_fields_ = [('x', ctypes.c_double), ('y', ctypes.c_double),
			('w', ctypes.c_double), ('h', ctypes.c_double)]

	_cg = ctypes.CDLL(util.find_library('CoreGraphics'))
	_cf = ctypes.CDLL(util.find_library('CoreFoundation'))
	_cg.CGEventCreate.restype = ctypes.c_void_p
	_cg.CGEventCreate.argtypes = [ctypes.c_void_p]
	_cg.CGEventGetLocation.restype = _CGPoint
	_cg.CGEventGetLocation.argtypes = [ctypes.c_void_p]
	_cg.CGMainDisplayID.restype = ctypes.c_uint32
	_cg.CGDisplayBounds.restype = _CGRect
	_cg.CGDisplayBounds.argtypes = [ctypes.c_uint32]
	_cg.CGEventSourceFlagsState.restype = ctypes.c_uint64
	_cg.CGEventSourceFlagsState.argtypes = [ctypes.c_int32]
	_cf.CFRelease.argtypes = [ctypes.c_void_p]

	HID_STATE = 1         # kCGEventSourceStateHIDSystemState: the physical keys
	SHIFT_MASK = 0x20000  # kCGEventFlagMaskShift

	# macOS windows have no frame around the content
	FRAME = 0

	def cursorPos():
		"""Mouse position in points, origin bottom-left of the main display.

		On macOS TouchDesigner places its windows and panes in points, not
		pixels, so the Retina scale never enters into it.
		"""
		event = _cg.CGEventCreate(None)
		pt = _cg.CGEventGetLocation(event)
		_cf.CFRelease(event)
		# Quartz counts y down from the top of the main display
		return pt.x, _cg.CGDisplayBounds(_cg.CGMainDisplayID()).h - pt.y

	def shiftDown():
		return bool(_cg.CGEventSourceFlagsState(HID_STATE) & SHIFT_MASK)

else:
	from ctypes import wintypes

	# thickness of the window frame, in pixels
	FRAME = 8

	def cursorPos():
		"""Mouse position in TouchDesigner's desktop pixels (origin bottom-left)."""
		pt = wintypes.POINT()
		ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
		primary = next((m for m in monitors if m.isPrimary), monitors[0])
		return pt.x, primary.top + primary.bottom - pt.y

	def shiftDown():
		# The physical key state right now. The result is a 16-bit value whose
		# top bit means "down"; test that bit, the sign is not reliable here.
		return bool(ctypes.windll.user32.GetAsyncKeyState(VK_SHIFT) & 0x8000)


# Connect mode wires operators of the same family. The one exception is a
# Geometry COMP taking a SOP or POP, which is how geometry gets rendered:
# the new Geometry COMP is given an In and an Out inside, the way the
# built-in OP Create dialog does it when a SOP or POP wire is dropped.
GEOMETRY_SOURCES = ('SOP', 'POP')


def canWire(sourceFamily, family, cls):
	"""Whether connect mode wires a new operator (family, class) to a source
	of sourceFamily."""
	if family == sourceFamily:
		return True
	return sourceFamily in GEOMETRY_SOURCES and cls.__name__ == 'geometryCOMP'


def prepareGeometry(geo, family):
	"""Replace a new Geometry COMP's default contents with an In and an Out
	of family, so the COMP gets an input to wire to."""
	for c in list(geo.children):
		c.destroy()
	kinds = {c.__name__: c for c in families[family]}
	inOp = geo.create(kinds['in' + family], 'in1')
	outOp = geo.create(kinds['out' + family], 'out1')
	inOp.nodeX, inOp.nodeY = 0, 0
	outOp.nodeX, outOp.nodeY = 200, 0
	outOp.inputConnectors[0].connect(inOp)
	outOp.display = outOp.render = True


class QuickSearchExt:

	def __init__(self, ownerComp):
		self.ownerComp = ownerComp
		self.popup = ownerComp.op('popup')
		self.search = ownerComp.op('popup/search')
		self.window = ownerComp.op('window1')
		self.query = ''
		self.results = []
		self.rowIndex = 0
		self.family = None
		self.preferred = None
		self.lastFamily = 'TOP'
		self.isOpen = False
		self.session = 0
		self.target = None
		self.nodePos = (0, 0)
		self.screenPos = (0, 0)
		self.source = None
		self.index = []
		self.buildIndex()

	# ------------------------------------------------------------ index

	def buildIndex(self):
		byLabel = {}
		for fam in FAMILIES:
			for cls in families.get(fam, []):
				label = getattr(cls, 'label', None)
				if not label:
					continue
				entry = byLabel.setdefault(label.lower(), {'label': label, 'fams': {}})
				entry['fams'][fam] = cls
		self.index = []
		for key, entry in byLabel.items():
			words = key.split()
			entry['words'] = words
			entry['compact'] = ''.join(words)
			entry['initials'] = ''.join(w[0] for w in words)
			self.index.append(entry)

	def score(self, entry, tokens, compactQuery):
		compact = entry['compact']
		words = entry['words']
		if compact.startswith(compactQuery):
			return 0
		if any(w.startswith(compactQuery) for w in words):
			return 1
		if len(words) > 1 and entry['initials'].startswith(compactQuery):
			return 2
		if len(tokens) > 1 and self.matchWordStarts(words, tokens):
			return 2
		if compactQuery in compact:
			return 3
		return None

	@staticmethod
	def matchWordStarts(words, tokens):
		# every token must start a word, in order ("m f o" -> Movie File Out)
		i = 0
		for token in tokens:
			while i < len(words) and not words[i].startswith(token):
				i += 1
			if i == len(words):
				return False
			i += 1
		return True

	def Search(self, query, family=None):
		"""Operators matching query, best first.

		family: in connect mode, the source's family. Within each kind of
		match, operators that family has come first, since only those can
		be wired to the source. The others follow them, not filtered out,
		though they can fall past MAX_ROWS.
		"""
		tokens = query.lower().split()
		compactQuery = ''.join(tokens)
		if len(compactQuery) < MIN_CHARS:
			return []
		found = []
		for entry in self.index:
			s = self.score(entry, tokens, compactQuery)
			if s is not None:
				other = bool(family) and not any(
					canWire(family, f, cls) for f, cls in entry['fams'].items())
				found.append((s, other, len(entry['compact']), entry['label'], entry))
		found.sort(key=lambda t: t[:4])
		return [t[4] for t in found[:MAX_ROWS]]

	# ------------------------------------------------------ open / close

	def OnShortcut(self, name):
		# trust the window, not the flag: if the window went away by any
		# other route the shortcut must still open the popup
		isOpen = self.isOpen and self.window.isOpen
		if name == self.ownerComp.par.Connectshortcut.eval().strip():
			# while the popup is open this key belongs to the search field
			# (the default, Shift+Tab, steps back through the families)
			if not isOpen:
				self.Open(connect=True)
		elif isOpen:
			self.Close()
		else:
			self.Open()

	def Open(self, connect=False):
		pane = ui.panes.current
		if pane is None or pane.type != PaneType.NETWORKEDITOR:
			return
		# connect mode: the new operator takes the current operator (the one
		# with the green outline) as its input
		current = pane.owner.currentChild if connect else None
		self.source = current if current and current.family in FAMILIES else None
		mx, my = cursorPos()
		bl, tr = pane.bottomLeft, pane.topRight
		# mouse (desktop units) -> network units
		cx = ui.windowX + FRAME + (bl.x + tr.x) / 2
		cy = ui.windowY + FRAME + (bl.y + tr.y) / 2
		self.nodePos = (pane.x + (mx - cx) / pane.zoom, pane.y + (my - cy) / pane.zoom)
		self.screenPos = (mx, my)
		self.target = pane.owner

		selected = [c for c in self.target.selectedChildren if c.family in FAMILIES]
		self.preferred = selected[0].family if selected else self.lastFamily
		if self.source:
			self.preferred = self.source.family
			self.search.par.placeholdertext = 'Connect from %s...' % self.source.name
		else:
			self.search.par.placeholdertext = PLACEHOLDER
		self.query = ''
		self.results = []
		self.rowIndex = 0
		self.session += 1
		self.isOpen = True
		self.search.par.text = ''
		self.Refresh()
		self.window.par.winopen.pulse()
		self.focusSearch(3)

	def Close(self):
		self.isOpen = False
		self.window.par.winclose.pulse()

	def focusSearch(self, delayFrames=1):
		# The search field must own the keyboard: while it is being edited
		# TouchDesigner routes keys to it instead of the network editor, so
		# typing does not trigger network shortcuts (delete, bypass, Tab...).
		#
		# Take it right away: delayed runs never fire while the timeline is
		# paused, so nothing here may depend on one. The delayed call is only
		# a second attempt for when the first came too early.
		self.search.setKeyboardFocus()
		run("args[0].focusNow(args[1])", self, self.session, delayFrames=delayFrames)

	def focusNow(self, session):
		if self.isOpen and session == self.session:
			self.search.setKeyboardFocus()

	# ------------------------------------------- search field callbacks

	def OnTextEdit(self, text):
		if not self.isOpen:
			return
		self.query = text
		self.results = self.Search(text, self.source.family if self.source else None)
		self.rowIndex = 0
		self.Refresh()

	def OnFocusEnd(self, reason):
		if not self.isOpen:
			return
		if reason == 'enter':
			if self.results:
				self.Place()
			else:
				self.Close()
		elif reason == 'escape':
			self.Close()
		elif reason == 'tab':
			self.cycleFamily(-1 if shiftDown() else 1)
			self.focusSearch()
		elif not self.cursorInPopup():
			# clicked somewhere else
			self.Close()
		# else: a click on a row or tag, which OnRowClick / OnTagClick handle

	def cursorInPopup(self):
		mx, my = cursorPos()
		if IS_MAC:
			# The mouse is reported in fractions of a point, but the window
			# is placed on whole points: right after opening, the mouse sits
			# just outside it. Test against where the window really is.
			w = self.window
			return w.x <= mx < w.x + w.width and w.y <= my < w.y + w.height
		left, top = self.screenPos
		return left <= mx <= left + WIDTH and top - self.popup.par.h.eval() <= my <= top

	# ------------------------------------------------------------- keys

	def OnKey(self, key, state):
		if not self.isOpen:
			return
		if key == 'tab':
			# Tab ends the edit; once the key is released the field can
			# take the focus back
			if not state:
				self.search.setKeyboardFocus()
			return
		if not state:
			return
		if key == 'esc':
			self.Close()
		elif key == 'up':
			self.moveRow(-1)
		elif key == 'down':
			self.moveRow(1)
		elif key == 'left':
			self.cycleFamily(-1)
		elif key == 'right':
			self.cycleFamily(1)

	def moveRow(self, step):
		if self.results:
			self.rowIndex = (self.rowIndex + step) % len(self.results)
			self.Refresh()

	def available(self):
		if not self.results:
			return []
		fams = self.results[self.rowIndex]['fams']
		return [f for f in FAMILIES if f in fams]

	def cycleFamily(self, step):
		avail = self.available()
		if len(avail) < 2:
			return
		i = avail.index(self.family) if self.family in avail else 0
		self.family = avail[(i + step) % len(avail)]
		self.preferred = self.family
		self.Refresh()

	def resolveFamily(self):
		avail = self.available()
		if not avail:
			self.family = None
		elif self.preferred in avail:
			self.family = self.preferred
		elif self.lastFamily in avail:
			self.family = self.lastFamily
		else:
			self.family = avail[0]

	# ------------------------------------------------------------ mouse

	def OnRowClick(self, i):
		if self.isOpen and i < len(self.results):
			self.rowIndex = i
			self.resolveFamily()
			self.Place()

	def OnTagClick(self, fam):
		if not self.isOpen:
			return
		if fam in self.available():
			self.family = fam
			self.Place()
		else:
			# a click on an inactive tag should not dismiss the popup
			self.session += 1
			self.focusSearch()

	# ------------------------------------------------------------ place

	@staticmethod
	def moveTo(node, x, y):
		"""Move node to (x, y) and its docked operators with it.

		Setting a position from Python moves only that operator; anything
		docked to it (a GLSL TOP's shader DATs, a Timer CHOP's callbacks...)
		would stay where it was created, at the network's origin.
		"""
		dx, dy = x - node.nodeX, y - node.nodeY
		node.nodeX, node.nodeY = x, y
		for d in node.docked:
			d.nodeX += dx
			d.nodeY += dy

	@staticmethod
	def footprint(node):
		"""Rectangles (x, y, w, h) of node and its docked operators,
		relative to node's position."""
		rects = [(0, 0, node.nodeWidth, node.nodeHeight)]
		for d in node.docked:
			rects.append((d.nodeX - node.nodeX, d.nodeY - node.nodeY, d.nodeWidth, d.nodeHeight))
		return rects

	def placeBeside(self, node, source):
		"""Put node to the right of source, level with it.

		The node and its docked operators are kept clear of the source's
		docked operators. If that spot is taken (a second branch from the
		same operator), step down until nothing overlaps.
		"""
		group = [source] + list(source.docked)
		x = max(c.nodeX + c.nodeWidth for c in group) + GAP_X
		y = source.nodeCenterY - node.nodeHeight / 2
		mine = self.footprint(node)
		top = max(ry + rh for _, ry, _, rh in mine)
		bottom = min(ry for _, ry, _, _ in mine)
		step = top - bottom + GAP_Y
		skip = {node.id} | {d.id for d in node.docked}
		others = [c for c in self.target.children if c.id not in skip]

		def free(x, y):
			for rx, ry, rw, rh in mine:
				ax, ay = x + rx, y + ry
				for c in others:
					if (ax < c.nodeX + c.nodeWidth and c.nodeX < ax + rw
							and ay < c.nodeY + c.nodeHeight and c.nodeY < ay + rh):
						return False
			return True

		for _ in range(50):
			if free(x, y):
				break
			y -= step
		self.moveTo(node, x, y)

	def Place(self):
		if not self.results or self.family is None or self.target is None:
			return
		entry = self.results[self.rowIndex]
		cls = entry['fams'][self.family]
		ui.undo.startBlock('Quick Search: %s %s' % (entry['label'], self.family))
		try:
			node = self.target.create(cls)
			node.viewer = True
			source = self.source if self.source and self.source.valid else None
			if source:
				wire = canWire(source.family, self.family, cls)
				if wire and self.family != source.family:
					prepareGeometry(node, source.family)
				self.placeBeside(node, source)
				if wire and source.outputConnectors and node.inputConnectors:
					node.inputConnectors[0].connect(source.outputConnectors[0])
			else:
				cx, cy = self.nodePos
				self.moveTo(node, cx - node.nodeWidth / 2, cy - node.nodeHeight / 2)
			for c in self.target.selectedChildren:
				c.selected = False
			node.selected = True
			node.current = True
		finally:
			ui.undo.endBlock()
		self.lastFamily = self.family
		self.Close()

	# ---------------------------------------------------------- display

	def Refresh(self):
		self.resolveFamily()
		popup = self.popup

		for i in range(MAX_ROWS):
			row = popup.op('row%d' % i)
			if i < len(self.results):
				row.par.display = True
				row.par.text = self.results[i]['label']
				r, g, b = BG_ROW_SEL if i == self.rowIndex else BG_ROW
				row.par.bgcolorr, row.par.bgcolorg, row.par.bgcolorb = r, g, b
			else:
				row.par.display = False

		avail = self.available()
		for fam in FAMILIES:
			tag = popup.op('tags/tag_' + fam)
			if fam in avail:
				color = ui.colors[fam] if fam in ui.colors else FALLBACK_COLOR
				current = fam == self.family
				gain = 1.3 if current else 0.8
				bg = tuple(min(1.0, c * gain + (0.08 if current else 0.04)) for c in color)
				font = (1, 1, 1) if current else (0.85, 0.85, 0.85)
				tag.par.bold = current
				tag.par.bottomborder = 'bordera' if current else 'off'
			else:
				bg, font = TAG_DIM_BG, TAG_DIM_FONT
				tag.par.bold = False
				tag.par.bottomborder = 'off'
			tag.par.bgcolorr, tag.par.bgcolorg, tag.par.bgcolorb = bg
			tag.par.fontcolorr, tag.par.fontcolorg, tag.par.fontcolorb = font

		h = SEARCH_H + TAGS_H + ROW_H * len(self.results)
		popup.par.h = h
		win = self.window
		win.par.winw, win.par.winh = WIDTH, h
		# keep the top-left corner pinned at the mouse position
		win.par.winoffsetx = self.screenPos[0]
		win.par.winoffsety = self.screenPos[1] - h
