#!/usr/bin/env python3

import subprocess, os, sys, threading, signal, shutil, re
from datetime import datetime

import DiskInfo
import TitleInfo
import FilePaths

# General constants
MAKEMKV_MINLENGTH = '--minlength=900' # 15 minutes
COLLECTION_MINLENGTH = 6000 # 100 minutes

# Environment variable names
OUTPUT_VID_DIR = 'OUTPUT_VID_DIR'
OUTPUT_VID_EXT = 'OUTPUT_VID_EXT'
HANDBRAKE_ARGS = 'HANDBRAKE_ARGS'
HANDBRAKE_ARGS_SD = 'HANDBRAKE_ARGS_SD'
HANDBRAKE_ARGS_HD = 'HANDBRAKE_ARGS_HD'
HANDBRAKE_ARGS_UHD = 'HANDBRAKE_ARGS_UHD'
DEVICE_FILTER = 'DEVICE_FILTER'

# The stop event to kill the main thread
stop = threading.Event()

# determineInterlacing Return codes
CODE_UNKNOWN = 0
CODE_PROGRESSIVE = 1
CODE_INTERLACED = 2
CODE_TELECINE = 3

def getDimensions(input):
	# Get the dimensions via ffmpeg
	print(f'>>> Getting video dimensions for {input}.')
	ffprobeProc = subprocess.Popen(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height', '-of', 'csv=p=0:s=x', input], stdout=subprocess.PIPE)
	ffprobeResult = ffprobeProc.wait()

	# Parse the output
	for line in ffprobeProc.stdout:
		line = line.decode().strip()
		searchResult = re.search(r'(\d+)x(\d+)x?', line)
		if searchResult is not None:
			width = int(searchResult.group(1))
			height = int(searchResult.group(2))
			return (width, height)

	return None

def ffmpegParse(results, stream):
	# Min/max thresholds for telecine/interlacing detection
	MIN_FREQUENCY_INTERLACE = 0.9
	MIN_FREQUENCY_PROGRESSIVE = 0.9
	MIN_FREQUENCY_TELECINE = 0.9
	MIN_RATIO_TELECINE_SINGLE_PI = 1.4
	MAX_RATIO_TELECINE_SINGLE_PI = 1.6
	MIN_RATIO_TELECINE_REPEAT_PI = 1.0
	MIN_RATIO_TELECINE_REPEAT_PI = 1.4
	MIN_RATIO_TELECINE_REPEAT_TFFBFF = 0.9
	MAX_RATIO_TELECINE_REPEAT_TFFBFF = 1.1

	repeatedFieldsNeither = 0
	repeatedFieldsTff = 0
	repeatedFieldsBff = 0
	singleFramesTff = 0
	singleFramesBff = 0
	singleFramesProgressive = 0
	multiFramesTff = 0
	multiFramesBff = 0
	multiFramesProgressive = 0
	multiFramesUndetermined = 0

	# Use ffmpeg output to find hard telecine or regular interlacing
	repeatRegex = r'Repeated Fields:.+Neither:\s+(\d+).+Top:\s+(\d+).+Bottom:\s+(\d+)'
	singleRegex = r'Single frame detection:.+TFF:\s+(\d+).+BFF:\s+(\d+).+Progressive:\s+(\d+)'
	multiRegex = r'Multi frame detection:.+TFF:\s+(\d+).+BFF:\s+(\d+).+Progressive:\s+(\d+).+Undetermined:\s+(\d+)'
	for line in stream:
		line = line.decode().strip()

		# Look for telecine
		searchResult = re.search(repeatRegex, line)
		if searchResult is not None:
			repeatedFieldsNeither = float(searchResult.group(1))
			repeatedFieldsTff = float(searchResult.group(2))
			repeatedFieldsBff = float(searchResult.group(3))
			continue

		searchResult = re.search(singleRegex, line)
		if searchResult is not None:
			singleFramesTff = float(searchResult.group(1))
			singleFramesBff = float(searchResult.group(2))
			singleFramesProgressive = float(searchResult.group(3))
			continue

		searchResult = re.search(multiRegex, line)
		if searchResult is not None:
			multiFramesTff = float(searchResult.group(1))
			multiFramesBff = float(searchResult.group(2))
			multiFramesProgressive = float(searchResult.group(3))
			multiFramesUndetermined = float(searchResult.group(4))
			continue

	if repeatedFieldsTff != 0 and repeatedFieldsBff != 0 and repeatedFieldsNeither != 0:
		# Detect telecine from repeated frames
		repeatedFieldsRatioTffBff = repeatedFieldsTff / repeatedFieldsBff
		if repeatedFieldsRatioTffBff > MIN_RATIO_TELECINE_REPEAT_TFFBFF and repeatedFieldsRatioTffBff < MAX_RATIO_TELECINE_REPEAT_TFFBFF:
			# The TFF-BFF ratio seems telecined, check the P=I ratio
			repeatedFieldsRatioPi = repeatedFieldsNeither / (repeatedFieldsTff + repeatedFieldsBff)
			if repeatedFieldsRatioPi > MIN_RATIO_TELECINE_REPEAT_PI and repeatedFieldsRatioPi < MAX_RATIO_TELECINE_REPEAT_PI:
				print('>>>- Found telecine.')
				results['code'] = CODE_TELECINE
				return

	singleFramesInterlaced = singleFramesTff + singleFramesBff
	if singleFramesInterlaced > 0 and singleFramesProgressive > 0:
		# Detect telecine from single frames
		singleFramesRatioPi = singleFramesProgressive / singleFramesInterlaced
		if singleFramesRatioPi > MIN_RATIO_TELECINE_SINGLE_PI and singleFramesRatioPi < MAX_RATIO_TELECINE_SINGLE_PI:
			print('>>>- Found telecine.')
			results['code'] = CODE_TELECINE
			return

	multiFramesInterlaced = multiFramesTff + multiFramesBff
	multiFramesTotal = multiFramesInterlaced + multiFramesProgressive + multiFramesUndetermined

	if (multiFramesInterlaced / multiFramesTotal) > MIN_FREQUENCY_INTERLACE:
		print('>>>- Found interlacing.')
		results['code'] = CODE_INTERLACED
		return

	if (multiFramesProgressive / multiFramesTotal) > MIN_FREQUENCY_PROGRESSIVE:
		print('>>>- Found progressive video.')
		results['code'] = CODE_PROGRESSIVE
		return

	# Couldn't figure it out withg any reasonable accuracy
	print('WARNING Unable to detect interlaced vs progressive video.')
	results['code'] = CODE_UNKNOWN

def ffprobeParse(results, stream):
	framesTotal = 0
	framesRepeat = 0
	framesInterlaced = 0

	# Min/max thresholds for telecine/interlacing detection
	MIN_FREQUENCY_INTERLACE = 0.9
	MIN_FREQUENCY_TELECINE_REPEAT = 0.32
	MAX_FREQUENCY_TELECINE_REPEAT = 0.42

	# Use the ffprobe output to detect soft telecine (repeated progressive frames in interlaced video)
	for line in stream:
		line = line.decode().strip()
		if line.startswith('media_type=video'):
			framesTotal = framesTotal + 1
		if line == 'repeat_pict=1':
			framesRepeat = framesRepeat + 1
		if line == 'interlaced_frame=1':
			framesInterlaced = framesInterlaced + 1

	# Determine the repeat and interlacing frequency
	repeatFrequency = framesRepeat / framesTotal
	interlaceFrequency = framesInterlaced / framesTotal

	# Detect (soft) telecine
	if repeatFrequency > MIN_FREQUENCY_TELECINE_REPEAT and repeatFrequency < MAX_FREQUENCY_TELECINE_REPEAT:
		print('>>>- Found telecine')
		results['code'] = CODE_TELECINE
		return

	# Detect (properly tagged) interlacing
	if interlacFrequency > MIN_FREQUENCY_INTERLACE:
		print('>>>- Found interlacing.')
		results['code'] = CODE_INTERLACED
		return

	results['code'] = CODE_UNKNOWN

def determineInterlacing(input):
	# Sampling limits
	SAMPLE_SECONDS = 300 # 5 minutes

	# First check for a 3:2 ratio of progressive/interlaced frames (telecine)
	print(f'>>> Checking for interlacing/telecine in {input} via ffprobe.')
	ffprobeProc = subprocess.Popen(['ffprobe', '-read_intervals', f'%+{SAMPLE_SECONDS}', '-show_frames', input], stdout=subprocess.PIPE)

	results = {}

	# Start a thread to process the ffprobe output
	ffprobeThread = threading.Thread(target=ffprobeParse, args=(results, ffprobeProc.stdout))
	ffprobeThread.start()

	# Wait for the process and the thread to finish
	ffprobeResult = ffprobeProc.wait()
	ffprobeThread.join()

	# Handle ffprobe results, if a clear determination was made then return that
	if ffprobeResult == 0:
		if 'code' in results:
			if results['code'] != CODE_UNKNOWN:
				return results['code']
	else:
		print(f'WARNING ffprobe failed, code: {ffprobeResult}.')

	# ffprobe not detecting interlacing doesn't mean the video is progressive
	# so at this point we need to use ffmpeg's idet filter

	# Run ffmpeg's idet filter
	print(f'>>> Checking for interlacing/telecine in {input} via ffmpeg idet.')
	ffmpegProc = subprocess.Popen(['ffmpeg', '-an', '-sn', '-dn', '-i', input, '-filter:v', 'idet', '-t' , str(SAMPLE_SECONDS), '-f', 'null', '-'], stderr=subprocess.PIPE)

	# Start a thread to process the ffmpeg output
	ffmpegThread = threading.Thread(target=ffmpegParse, args=(results, ffmpegProc.stderr))
	ffmpegThread.start()

	# Wait for the ffmpeg proc and thread
	ffmpegResult = ffmpegProc.wait()
	ffmpegThread.join()

	# Handle ffmpeg results, and just return that (there's nothing else to fall back on)
	if ffmpegResult == 0:
		if 'code' in results:
			if results['code'] != CODE_UNKNOWN:
				return results['code']
	else:
		print(f'WARNING ffmpeg failed, code: {ffprobeResult}.')
		return CODE_UNKOWN


def filterStream(input, output, filterPattern, invert=False):

	line = []
	previousWasCarriageReturn = False
	bytes = input.read(1)
	while len(bytes) > 0:
		if bytes[0] == b'\n' and previousWasCarriageReturn:
			bytes = input.read(1)
			continue

		if bytes[0] == b'\r':
			previousWasCarriageReturn = True

		if bytes[0] == b'\r' or bytes[0] == b'\n':
			text = line.decode()

			print(f'PARSED OUTPUT LINE: {text}')

			# Filters the input stream using the filterPattern and write the reults to output
			match = re.match(filterPattern, text)
			if (not invert and match) or (invert and not match):
				print(text, file=output)

			line = []
			bytes = input.read(1)
			continue

		previousWasCarriageReturn = False
		line.append(bytes[0])
		bytes = input.read(1)

def getInfo(drivePath):
	cinfoReg = r'^CINFO:(\d+),(\d+),"?(.+?)"?$'
	tinfoReg = r'^TINFO:(\d+),(\d+),(\d+),"?(.+?)"?$'

	# Get the disk info using MakeMKV
	makemkvDrive = f'dev:{drivePath}'
	print(f'>>> Getting disk info (using MakeMKV) from {makemkvDrive}...')
	makemkvProc = subprocess.Popen(['makemkvcon', '--robot', MAKEMKV_MINLENGTH, 'info', makemkvDrive], stdout=subprocess.PIPE)
	makemkvResult = makemkvProc.wait()
	if makemkvResult != 0:
		print(f'ERROR MakeMKV failed, code: {makemkvResult}.')
		return None, None

	diskInfo = DiskInfo.DiskInfo()
	trackInfoById = {}

	# Parse the disk info
	for line in makemkvProc.stdout:
		line = line.decode().strip()

		if line.startswith('CINFO:'):
			# This line is disk data
			searchResult = re.search(cinfoReg, line)
			attributeId = int(searchResult.group(1))
			attributeValue = searchResult.group(3)
			match attributeId:
				case 1:
					# Disk type
					diskInfo.type = attributeValue
				case 2:
					# Disk name/label
					diskInfo.label = attributeValue
				case 32:
					# Disk id (volume name)
					diskInfo.id = attributeValue

					# Also use as a backup for the label
					if diskInfo.label is None:
						diskInfo.Label = attributeValue

		if line.startswith('TINFO:'):
			# This line is track/title info
			searchResult = re.search(tinfoReg, line)

			# Note: this is the track number in the output which is distinct
			# from the track id (which is the value of attribute 24)
			trackNum = int(searchResult.group(1))

			attributeId = int(searchResult.group(2))
			attributeValue = searchResult.group(4)

			# Make sure this track is in the dict
			if trackNum not in trackInfoById:
				trackInfoById[trackNum] = TitleInfo.TitleInfo()
				trackInfoById[trackNum].mkmkvId = trackNum
			trackInfo = trackInfoById[trackNum]

			match attributeId:
				case 2:
					# Track name/label
					trackInfo.label = attributeValue
				case 9:
					# Duration
					trackInfo.parseDuration(attributeValue)
				case 24:
					# Track id
					trackInfo.id = int(attributeValue)
				case 27:
					# Video file name
					trackInfo.filename = attributeValue
				case 49:
					# Comment (useable as a backup to the track label)
					if trackInfo.label is None:
						trackInfo.label = attributeValue

	# Last resort if there is no disk label, use lsblk
	if diskInfo.label is None:
		lsblkProc = subprocess.Popen(['lsblk', '-n', '-o', 'LABEL', drivePath], stdout=subprocess.PIPE)
		lsblkResult = lsblkProc.wait()
		if lsblkResult != 0:
			print(f'ERROR blkid failed, code: {lsblkResult}.')
			return None, None
		for line in lsblkProc.stdout:
			line = line.decode().strip()
			if line != '':
				driveInfo.label = line
				break

	# Return the results
	trackInfo = list(trackInfoById.values())
	if len(trackInfo) > 1:
		trackInfo.sort(key = lambda x: x.id)
	print(f'Got disk info: {diskInfo} and track info: {trackInfo}')
	return diskInfo, trackInfo

def rip(drivePath, workDir):
	# Rip the disk in this drive

	# TODO: Make this function cancel subprocesses and cleanup if the stop event is set

	# Step 0: Ensure the rip and transcode directories exist and are clean
	ripDir = os.path.join(workDir, 'rip')
	transcodeDir = os.path.join(workDir, 'transcode')
	if os.path.exists(ripDir):
		# Delete the rip dir
		print('WARNING: Old rip directory exists, deleting it.')
		shutil.rmtree(ripDir)
	if os.path.exists(transcodeDir):
		# Delete the transcode directory
		print('WARNING: Old transcode directory exists, deleting it.')
		shutil.rmtree(transcodeDir)
	os.mkdir(ripDir)
	os.mkdir(transcodeDir)

	# Step 1: Get the disk metadata
	(diskInfo, trackInfo) = getInfo(drivePath)
	if diskInfo is None or trackInfo is None or len(trackInfo) < 1:
		print('ERROR: Failed to get any track information.')
		return

	# Sort tracks by length descending
	trackInfo.sort(key=lambda x: x.duration, reverse=True)

	# Determine if there is a combined track that must be removed
	OFFSET = 0.01
	totalLength = trackInfo[0].duration
	if len(trackInfo) > 2:
		totalLength = sum(map(lambda x: x.duration, trackInfo[1:]))
		min = totalLength - (totalLength * OFFSET)
		max = totalLength + (totalLength * OFFSET)
		if trackInfo[0].duration >= min and trackInfo[0].duration <= max:
			# The longest track is actually just all the "real" tracks combined
			print(f'>>>-- Combined track detected (track {trackInfo[0].id}), skipping.')
			trackInfo = trackInfo[1:]

	# Sort by title id to ensure earlier tracks remain earlier (undo the sort by length)
	trackInfo.sort(key=lambda x: x.id)

	# Get the extension and output directory
	outputExt = os.environ[OUTPUT_VID_EXT]
	outputDir = os.environ[OUTPUT_VID_DIR]
	handbrakeArgs = os.environ[HANDBRAKE_ARGS].split()
	handbrakeArgsSd = os.environ[HANDBRAKE_ARGS_SD].split()
	handbrakeArgsHd = os.environ[HANDBRAKE_ARGS_HD].split()
	handbrakeArgsUhd = os.environ[HANDBRAKE_ARGS_UHD].split()

	# Generate all the paths for every track
	paths = []
	for i in range(len(trackInfo)):
		paths.append(FilePaths.FilePaths())
		paths[i].buildPaths(ripDir, transcodeDir, outputDir, outputExt, diskInfo, trackInfo[i], i)
	print(f'>>> Built paths:\n{"\n".join(map(lambda x: str(x), paths))}')

	# Step 2: Run MakeMKV
	makemkvDrive = f'dev:{drivePath}'
	for path in paths:
		track = trackInfo[path.trackIndex]
		print(f'>>> Ripping {diskInfo.name} track {track.mkmkvId} ({track.label}) from {makemkvDrive} into {path.ripDir} using MakeMKV...')
		makemkvProc = subprocess.Popen(['makemkvcon', '--decrypt', 'mkv', makemkvDrive, str(track.mkmkvId), path.ripDir])
		makemkvResult = makemkvProc.wait()
		if makemkvResult != 0:
			print(f'ERROR: MakeMKV failed, code: {makemkvResult}.')
			return

	# Step 3: Transcode each file in the track list
	for path in paths:
		handbrakeCmd = ['HandBrakeCLI', '-i', path.ripFile, '-o', path.transcodeFile]

		# Step 3.1: Determine interlacing
		interlacing = determineInterlacing(path.ripFile)

		if interlacing == CODE_PROGRESSIVE:
			print('>>> Detected progressive video, turing off all deinterlacing filters.')
			handbrakeCmd.extend(['--no-comb-detect', '--no-decomb', '--no-detelecine', '--no-deinterlace'])
		elif interlacing == CODE_INTERLACED or interlacing == CODE_TELECINE:
			print('>>> Detected interlaced or telecined video, using "--no-comb-detect --decomb".')
			handbrakeCmd.extend(['--no-comb-detect', '--decomb'])
		else:
			print('WARNING: Unable to determine interlace vs progressive, using "--comb-detect --decomb".')
			handbrakeCmd.extend(['--comb-detect', '--decomb'])

		# Step 3.2: Determine video dimensions
		dimensions = getDimensions(path.ripFile)
		if dimensions is None:
			print(f'ERROR: Failed to get video dimensions.')
			return
		if dimensions[1] < 500:
			print(f'>>> Detected SD video (height {dimensions[1]} is less than 500).')
			handbrakeCmd.extend(handbrakeArgsSd)
		elif dimensions[1] < 1200:
			print(f'>>> Detected HD video (height {dimensions[1]} is less than 1200).')
			handbrakeCmd.extend(handbrakeArgsHd)
		else:
			print(f'>>> Detected UHD video (height {dimensions[1]} is greater than 1200).')
			handbrakeCmd.extend(handbrakeArgsUhd)

		# Run Handbrake
		print(f'>>> Transcoding {path.ripFile} to {path.transcodeFile} using HandBrake...')
		handbrakeCmd.extend(handbrakeArgs)
		handbrakeProc = subprocess.Popen(handbrakeCmd, stdout=subprocess.PIPE)

		# Start the handbrake output filter thread
		filterThread = threading.Thread(target=filterStream, args=(handbrakeProc.stdout, sys.stdout, r'Encoding: task.+\d{2}\.[1-9]\d.+ETA', True))
		filterThread.daemon = True
		filterThread.start()

		# Start the handbrake process
		handbrakeResult = handbrakeProc.wait()

		# Check the handbrake process result
		if handbrakeResult != 0:
			print(f'ERROR: HandBrake failed, code: {handbrakeResult}.')
			return

	# Step 4: Move every transcoded track to the output
	for path in paths:
		print(f'>>> Moving output from {path.transcodeFile} to {path.outputFile}...')
		os.makedirs(path.outputDir, exist_ok=True)
		shutil.move(path.transcodeFile, path.outputFile)

	# Step 5: Eject
	print(f'>>> Ejecting drive {drivePath}...')
	ejectProc = subprocess.Popen(['eject', drivePath])
	ejectResult = ejectProc.wait()
	if ejectResult != 0:
		print(f'WARNING: Unable to eject drive {drivePath}, code: {ejectResult}.')

	# Cleanup
	print(f'>>> Cleaning up work directories ({ripDir}, {transcodeDir})...')
	shutil.rmtree(ripDir)
	shutil.rmtree(transcodeDir)
	return

ripThreads = {}
ripLock = threading.Semaphore()
def ripLocked(drivePath, rootDir):
	# Get the rip thread lock
	ripLock.acquire()
	try:
		# Check the drive to see if it is in use
		if drivePath in ripThreads and ripThreads[drivePath] is not None and ripThreads[drivePath].is_alive():
			# Device is busy
			print(f'Device is already in use: {drivePath}. Skipping event.')
			return 0

		# Save this thread as the active one for this device
		ripThreads[drivePath] = threading.current_thread()
	finally:
		ripLock.release()

	# Start the rip operation
	return rip(drivePath, rootDir)

def udevParse(udevStream, rootDir):
	# Event constants
	DEVNAME = 'DEVNAME'
	DISK_EJECT_REQUEST = 'DISK_EJECT_REQUEST'
	DISK_MEDIA_CHANGE = 'DISK_MEDIA_CHANGE'

	deviceFilter = os.environ[DEVICE_FILTER]

	evtData = {}

	print('Reading udev events...')

	# Read the udev events and make them into groups
	for line in udevStream:
		line = line.decode().strip()
		if line == '':
			print(f'Handling udev event: {evtData}')

			# Ignore eject request events
			if DISK_EJECT_REQUEST in evtData.keys():
				# This is an eject request
				print(f'Ignoring eject request event.')
				evtData = {}
				continue

			# Ignore events that are not media changes
			if DISK_MEDIA_CHANGE not in evtData.keys() or evtData[DISK_MEDIA_CHANGE] != '1':
				# This is not a media change event
				print(f'Ignoring non-media-change event.')
				evtData = {}
				continue

			# Be sure this event has a drive associated
			if DEVNAME not in evtData.keys():
				# The device is missing from the event
				print(f'WARNING: The {DEVNAME} key is missing from the udev event. Skipping event.')
				evtData = {}
				continue

			# Get the drive path and number
			drivePath = evtData[DEVNAME]

			# Ignore devices that don't match the filter
			if re.match(deviceFilter, drivePath) is None:
				# This device does not match the filter
				print(f'Device {drivePath} does not match filter {deviceFilter}, ignoring.')
				evtData = {}
				continue

			# Start a thread to handle the event
			ripThread = threading.Thread(target=ripLocked, args=(drivePath, rootDir))
			ripThread.daemon = True
			ripThread.start()

			# Reset event data
			evtData = {}
		elif '=' in line:
			# Add this event variable to the event
			evtLine = line.partition('=')
			evtData[evtLine[0]] = evtLine[2]

def main():
	# ASSUMPTION: A writeable directory is mounted at /etc/autorip
	rootDir = '/etc/autorip'
	logFile = f'{rootDir}/autorip.log'

	# Copy the output to the log file
	teeProc = subprocess.Popen(['tee', logFile], stdin=subprocess.PIPE)
	# Cause tee's stdin to get a copy of our stdin/stdout
	# (as well as that of any child processes we spawn)
	os.dup2(teeProc.stdin.fileno(), sys.stdout.fileno())
	os.dup2(teeProc.stdin.fileno(), sys.stderr.fileno())

	print('Starting autorip...')

	# Run the MakeMKV setup script
	# This stays a shell script so it can also run in the Dockerfile
	makemkvProc = subprocess.Popen(['/bin/sh', '/opt/autorip/setupmakemkv.sh'])
	makemkvResult = makemkvProc.wait()
	if makemkvResult != 0:
		print('Failed setting up MakeMKV')
		sys.exit(returnCode)
		return returnCode

	# Start the process to read udev events
	udevadmProc = subprocess.Popen(['udevadm', 'monitor', '--kernel', '--env', '-s', 'block', '-p'], stdout=subprocess.PIPE)

	# Start the thread to parse udev events
	udevParseThread = threading.Thread(target=udevParse, args=(udevadmProc.stdout, rootDir))
	udevParseThread.daemon = True
	udevParseThread.start()

	# Wait for the event to be signaled
	stop.wait()
	print('Stopping autorip...')

	# Kill the udev monitor process
	udevadmProc.kill()

def handler(signum, frame):
	# Handle the kill signal
	if signum == signal.SIGINT:
		print('Ctrl+C recieved.')
		stop.set()

# If this script is the entrypoint run the main logic
if __name__ == '__main__':
	# Set the signal handler
	signal.signal(signal.SIGINT, handler)

	# Start the main logic
	main()
