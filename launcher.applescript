-- What the Green Effect Studio app does when opened (read fresh each time, so updates change it).
-- argv = {list of dropped files}; empty when the app is clicked.
-- Keep this file plain ASCII.
on run argv
	set theFiles to {}
	try
		set theFiles to item 1 of argv
	end try
	if (count of theFiles) is 0 then
		set choice to button returned of (display dialog "Make an episode, or check on the one that's running (and the Sound lab)?" with title "Green Effect Studio" buttons {"Cancel", "Show progress", "Pick a video..."} default button 3 cancel button 1)
		if choice is "Show progress" then
			do shell script "nohup bash ~/GreenEffectStudio/run.sh >/dev/null 2>&1 &"
			return
		end if
		set theFiles to choose file with prompt "Pick your podcast recording" of type {"public.movie"} with multiple selections allowed
	end if
	set cmd to "nohup bash ~/GreenEffectStudio/run.sh"
	repeat with f in theFiles
		set cmd to cmd & " " & quoted form of (POSIX path of f)
	end repeat
	-- run.sh opens the progress window in the browser within a few seconds.
	do shell script cmd & " >/dev/null 2>&1 &"
end run
