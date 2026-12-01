Review the design of module {module}, using the reviewer skill ({skill}), which holds what every review shares. The instructions for reviewing a design follow.

Write the review at {review}. Say whether the design delivers what the vision and scope document asks of this module.
{criteria}{changed}
{kind}

About this session:
- This folder is a clean checkout of the main branch's tip.
- The script is `python3 {loop}`, for the `background` and `wait` commands.
- The vision and scope document is {vision} and the module list is {architecture}, in the plans folder {plans}, if they exist.
- The module's plan files are in {module_dir}/, and the project's agreed names are in {glossary}, if that file exists.
- The graded examples, past reviews the user agreed with or overturned, are in {graded}, if that file exists.
- Any captures go in {captures}/. The review and that folder are in the working folder, which git ignores, so leave every other file as it is.
- {session}

When a Must Fix needs changes in another module, give the paths to change on an `Affected plan files:` line in that finding. The script uses those paths to send the revision to a project-wide planner.

To finish, end with the last line the instructions give.
