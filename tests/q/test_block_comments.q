/ Regression for #3: a line holding only "/" opens a block comment that runs to
/ end of file (or to a line holding only "\"), silently dropping every
/ definition below it. No q source file may contain one it never closes.

blockCommentOpenedNotClosed:{[f]
  l:trim each read0 hsym f;
  (sum l~\:enlist "/")>sum l~\:enlist "\\"
 }

test_no_unterminated_block_comment:{
  files:`$system "find src/q -name '*.q'";
  bad:files where blockCommentOpenedNotClosed each files;
  if[count bad; {-1 "    unterminated block comment: ",string x} each bad];
  .test.assertEqual["no q file opens a block comment it never closes";0;count bad];
 }
