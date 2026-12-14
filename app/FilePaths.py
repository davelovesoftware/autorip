#!/usr/bin/env python3

import os

class FilePaths:
	def __init__(self):
		self.ripDir = None
		self.transcodeDir = None
		self.outputDir = None
		self.trackIndex = None
		self.ripFile = None
		self.transcodeFile = None
		self.outputFile = None

	def __repr__(self):
		return f'Track Index: {self.trackIndex}\n* Rip Dir: {self.ripDir}\n* Transcode Dir: {self.transcodeDir}\n* Rip File: {self.ripFile}\n* Transcode File: {self.transcodeFile}\n* Output File: {self.outputFile}'

	def buildPaths(self, ripDir, transcodeDir, outputDir, outputExt, diskInfo, trackInfo, trackIndex):
		self.ripDir = ripDir
		self.transcodeDir = transcodeDir
		self.outputDir = outputDir
		self.trackIndex = trackIndex
		self.ripFile = os.path.join(ripDir, trackInfo.filename)

		fileName = diskInfo.name
		if diskInfo.season is not None:
			fileName = fileName + f' S{diskInfo.season:02d}'
		if diskInfo.disc is not None:
			fileName = fileName + f' D{diskInfo.disc:02d}'
		if trackInfo.label is not None:
			fileName = fileName + f' {trackInfo.label}'
		fileName = fileName + f' T{trackInfo.id:02d}'

		path = diskInfo.name
		if diskInfo.season is not None:
			path = os.path.join(path, f'Season {diskInfo.season:02d}')

		self.transcodeFile = os.path.join(transcodeDir, fileName) + outputExt
		self.outputFile = os.path.join(outputDir, path, fileName) + outputExt
