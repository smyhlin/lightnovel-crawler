from lncrawl.templates.novelfull import NovelFullTemplate


class Novel_Bin(NovelFullTemplate):
    base_url = ["https://novel-bin.com/"]
    request_rate_limit = 1
    chapter_list_on_novel_page = True
    strip_reader_ads = True
