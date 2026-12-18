<?php
// The worker answers resident requests. Fresh requests execute this file, which has
// to exist so the document root resolves.
printf("who=front-controller pid=%d\n", getmypid());
