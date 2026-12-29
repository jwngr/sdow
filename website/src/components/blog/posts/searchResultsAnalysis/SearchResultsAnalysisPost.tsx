import {getNumberWithCommas, getWikipediaPageUrl} from '../../../../utils';
import {BarChart} from '../../../charts/BarChart';
import {Table} from '../../../charts/Table';
import {StyledTextLink} from '../../../common/StyledTextLink';
import layout from '../../BlogLayout.module.css';
import {BlogTitle} from '../../BlogTitle';
import {NewsletterSignupForm} from '../../NewsletterSignupForm';
import {SEARCH_RESULTS_ANALYSIS_POST} from '../data';
import * as data from './data';
import elevenDegreesOfSeparationSearchImage from './elevenDegreesOfSeparationSearch.webp';
import styles from './SearchResultsAnalysisPost.module.css';

const {title, author, date} = SEARCH_RESULTS_ANALYSIS_POST;

export const SearchResultsAnalysisPost = () => (
  <div className={layout.blogWrapper}>
    <BlogTitle postTitle={title} />

    <h1 className={styles.title}>{title}</h1>
    <p className={styles.subtitle}>
      <StyledTextLink text={author} href="https://jwn.gr" /> | {date}
    </p>

    <p className={styles.paragraph}>
      A little over two weeks ago, I released{' '}
      <StyledTextLink text="Six Degrees of Wikipedia" href="/" />, a website which allows you to
      find the shortest hyperlinked paths between any two pages on the world's largest free online
      encyclopedia. This morning, it surpassed 500,000 searches! With that decent sample size, I
      dove into the data and found some interesting &mdash; and sometimes comical &mdash; insights.
    </p>

    <h2 className={styles.sectionTitle}>Most Popular Searches</h2>

    <p className={styles.paragraph}>
      Despite Wikipedia comprising almost six million pages, only{' '}
      <b>{data.percentUniqueSearches}%</b> of the searches have been unique, meaning one out of
      every four searches is for something that has already been searched:
    </p>

    <div className={styles.statsWrapper}>
      <div className={styles.stat}>
        <p>Total Searches</p>
        <p>{getNumberWithCommas(data.totalSearches)}</p>
      </div>

      <div className={styles.stat}>
        <p>Unique Searches</p>
        <p>{getNumberWithCommas(data.uniqueSearches)}</p>
      </div>
    </div>

    <p className={styles.paragraph}>
      The main reason for this is that some searches were <i>really</i> popular. Each of the top
      searches can be traced back to an online forum or website where someone posted a search they
      thought was funny or intriguing, leading others to click the link and try it themselves. Here
      are the top ten by search count, including the source where each was shared:
    </p>

    <Table
      headers={data.mostPopularSearchesHeaders}
      rows={data.mostPopularSearches.map((searchInfo) => {
        const searchUrl = `/?source=${encodeURIComponent(
          searchInfo.sourcePageTitle
        )}&target=${encodeURIComponent(searchInfo.targetPageTitle)}`;
        const searchLink = (
          <StyledTextLink
            text={`${searchInfo.sourcePageTitle} → ${searchInfo.targetPageTitle}`}
            href={searchUrl}
          />
        );
        const referenceLink = (
          <StyledTextLink text={searchInfo.referenceText} href={searchInfo.referenceUrl} />
        );
        return [
          searchLink,
          searchInfo.degreesOfSeparation === null
            ? 'No path'
            : searchInfo.degreesOfSeparation.toString(),
          getNumberWithCommas(searchInfo.numberOfSearches),
          referenceLink,
        ];
      })}
    />

    <p className={styles.paragraph}>
      The ability to share searches via URLs was a last-minute feature added the day before
      releasing the project. These numbers make me glad I added it.
    </p>

    <h2 className={styles.sectionTitle}>Most Popular Pages</h2>

    <p className={styles.paragraph}>
      Filtering out duplicates and looking at the total count of searches which include a page as
      either the start or end of the search, the following pages were most popular:
    </p>

    <Table
      headers={data.mostPopularPagesHeaders}
      rows={data.mostPopularPages.map((pageInfo) => {
        const link = (
          <StyledTextLink
            text={pageInfo.pageTitle}
            href={getWikipediaPageUrl(pageInfo.pageTitle)}
          />
        );
        return [link, getNumberWithCommas(pageInfo.numberOfSearches)];
      })}
    />

    <p className={styles.paragraph}>
      Quite a lineup right there! Hitler runs away with the top spot, which is not too surprising
      because internet and because of the somewhat popular{' '}
      <StyledTextLink
        text="Clicks to Hitler"
        href="https://en.wikipedia.org/wiki/Wikipedia:Wiki_Game#Variations"
      />{' '}
      game in which you try to navigate to Hitler's Wikipedia page from other Wikipedia pages. On a
      related note, my apologies to the{' '}
      <StyledTextLink text="r/degreestohitler" href="https://www.reddit.com/r/degreestohitler/" />{' '}
      subreddit for possibly spoiling all their fun.
    </p>

    <p className={styles.paragraph}>
      After Hitler, you've got the last two United States Presidents, the son of God (to many),
      Kevin Bacon of{' '}
      <StyledTextLink
        text="Six Degrees of Kevin Bacon"
        href="https://en.wikipedia.org/wiki/Six_Degrees_of_Kevin_Bacon"
      />{' '}
      fame, another{' '}
      <StyledTextLink
        text="Wikipedia game variant"
        href="https://en.wikipedia.org/wiki/Wikipedia:Getting_to_Philosophy"
      />
      , some favorite topics from Hacker News, and... an experimental hip hop group from Sacramento
      called <StyledTextLink text="Death Grips" href="https://en.wikipedia.org/wiki/Death_Grips" />.
      That last one caught me by surprise. After some online searching, all I could come up with to
      explain it was an r/deathgrips thread from last month called{' '}
      <StyledTextLink
        text="Six Degrees of Death Grips"
        href="https://www.reddit.com/r/deathgrips/comments/7q9l51/six_degrees_of_death_grips/"
      />
      . If you have any more information to explain this, please let me know.
    </p>

    <h2 className={styles.sectionTitle}>Average Degrees of Separation</h2>

    <p className={styles.paragraph}>
      People seem to be consistently surprised about how few clicks it takes to get from one
      Wikipedia page to another. It actually takes some time and effort to find pages which are
      separated by four or more degrees. Across all unique searches, here is the average degrees of
      separation:
    </p>

    <div className={styles.statsWrapper}>
      <div className={styles.stat}>
        <p>Average Degrees of Separation</p>
        <p>{data.averageDegreesOfSeparation.toFixed(4)}&deg;</p>
      </div>
    </div>

    <p className={styles.paragraph}>
      <i>
        <b>Note:</b> The average above does not include searches with the same start and end page
        (that is, with zero degrees of separation) nor searches with no path between the start and
        end pages.
      </i>
    </p>

    <p className={styles.paragraph}>
      This number is far from scientific and probably does not extrapolate to the entire graph since
      the pages people think to search for are likely more connected than most. I expect if you pick
      any two pages at random, they will on average have more degrees of separation than the number
      above. But this does make me wonder if my my site should more accurately be called{' '}
      <b>Three Degrees of Wikipedia</b>.
    </p>

    <h2 className={styles.sectionTitle}>Most Degrees of Separation</h2>

    <p className={styles.paragraph}>
      Averages can be useful, but it is often much more interesting to look at outliers. And when I
      did, I came across some searches with degrees of separation that were much higher than
      expected. The longest path found to date is{' '}
      <StyledTextLink text="Embleton → McCombie" href="/?source=Embleton&target=McCombie" /> which
      has an incredible <b>11 degrees</b> of separation thanks to a long tail at the end of the
      search path:
    </p>

    <img
      className={styles.image}
      src={elevenDegreesOfSeparationSearchImage}
      alt="Six Degrees of Wikipedia results graph from 'Embleton' to 'McCombie'"
    />

    <p className={styles.paragraph}>
      Looking at a histogram of searches according to their degrees of separation, it becomes clear
      how rare it is for searches to have 6 or more degrees of separation:
    </p>

    <BarChart data={data.degreesOfSeparationHistogramData} />

    <p className={styles.paragraph}>
      Big shout out to the {getNumberWithCommas(data.degreesOfSeparationHistogramData[0])} people
      who tried searches with the same start and end pages. Thanks for keeping me honest.
    </p>

    <h2 className={styles.sectionTitle}>Searches With The Most Paths</h2>

    <p className={styles.paragraph}>
      It is not only surprising how few clicks it takes to get from one page to another, but also
      how many different paths you can take to get there. Here are the searches with the most result
      paths for each degree of separation:
    </p>

    <Table
      headers={data.mostPathSearchesHeaders}
      rows={data.mostPathSearches.map((searchInfo) => {
        const searchUrl = `/?source=${encodeURIComponent(
          searchInfo.sourcePageTitle
        )}&target=${encodeURIComponent(searchInfo.targetPageTitle)}`;
        const link = (
          <StyledTextLink
            text={`${searchInfo.sourcePageTitle} → ${searchInfo.targetPageTitle}`}
            href={searchUrl}
          />
        );
        return [
          link,
          searchInfo.degreesOfSeparation,
          getNumberWithCommas(searchInfo.numberOfPaths),
        ];
      })}
    />

    <h2 className={styles.sectionTitle}>Searches With No Paths</h2>

    <p className={styles.paragraph}>
      It turns out you cannot reach every page from any other page. Some pages are dead ends or part
      of their own small islands with few incoming and outgoing links. In fact,{' '}
      <b>{data.percentNoPathsSearches}%</b> of all unique searches have no path from the start to
      end pages:
    </p>

    <div className={styles.statsWrapper}>
      <div className={styles.stat}>
        <p>Searches With No Paths</p>
        <p>{getNumberWithCommas(data.searchesWithNoPaths)}</p>
      </div>
    </div>

    <h2 className={styles.sectionTitle}>Server Response Times</h2>

    <p className={styles.paragraph}>
      One of the most difficult parts of making <b>Six Degrees of Wikipedia</b> &mdash; and the one
      that took up a large chunk of my time &mdash; was making it fast. After looking at server
      response times over the past two weeks, I'm really pleased with how quickly results are found.
      Here are some stats:
    </p>

    <div className={styles.statsWrapper}>
      <div className={styles.stat}>
        <p>Average Server Response Time</p>
        <p>{data.averageDuration} s</p>
      </div>
      <div className={styles.stat}>
        <p>Median Server Response Time</p>
        <p>{data.medianDuration} s</p>
      </div>
      <div className={styles.stat}>
        <p>95th Percentile Server Response Time</p>
        <p>{data.percentile95Duration} s</p>
      </div>
      <div className={styles.stat}>
        <p>99th Percentile Server Response Time</p>
        <p>{data.percentile99Duration} s</p>
      </div>
    </div>

    <p className={styles.paragraph}>
      <i>
        <b>Note:</b> The times above represent time taken on the server and do not include the
        entire response time, which varies depending on the location of the user who made the
        request and their network speed.
      </i>
    </p>

    <p className={styles.paragraph}>
      <i>
        <b>Another note:</b> The search itself runs much faster than the times above. Most of the
        time is actually spent querying the Wikipedia API to fetch page information like image URLs
        and descriptions which are not stored in my database.
      </i>
    </p>

    <p className={styles.paragraph}>
      Because I was curious, I decided to see what search had the longest response time. The search
      itself has little to do with how long it took to respond. It just happened to be made during a
      time of high traffic in which my server was responding slowly. But, boy oh boy, was I rewarded
      when I discovered what the actual search was:
    </p>

    <div className={styles.statsWrapper}>
      <div className={styles.stat}>
        <p>Longest Response Time</p>
        <StyledTextLink
          text="Penis → Adolf Hitler"
          href="https://www.sixdegreesofwikipedia.com/?source=Penis&target=Adolf%20Hitler"
        />
        <p>38.96 s</p>
      </div>
    </div>

    <p className={styles.paragraph}>Sometimes you gotta love the internet...</p>

    <h2 className={styles.sectionTitle}>Show Me The SQL</h2>

    <p className={styles.paragraph}>
      For those fellow developers out there who are interested in the SQL queries used to generate
      these stats, you can find them all on{' '}
      <StyledTextLink
        text="this project's GitHub"
        href="https://github.com/jwngr/sdow/tree/main/website/src/components/blog/posts/searchResultsAnalysis/queries.txt"
      />
      . I will likely go into more detail on my server and database setup in a future post.
    </p>

    <h2 className={styles.sectionTitle}>Wrapping Up</h2>

    <p className={styles.paragraph}>
      <StyledTextLink text="Six Degrees of Wikipedia" href="/" /> captured the attention and
      excitement of so many people for the same reasons I decided to build it in the first place: it
      is entertaining to explore the concept and see the unexpected connections between seemingly
      random topics. It is also intriguing to dive into the stats behind the project like we just
      did.
    </p>

    <p className={styles.paragraph}>
      Are there other stats you would like to know? Or are there other topics related to the project
      you want to read about? If so, please reach out to me on{' '}
      <StyledTextLink text="Twitter" href="https://twitter.com/_jwngr" /> or{' '}
      <StyledTextLink text="GitHub" href="https://github.com/jwngr/sdow" />.
    </p>

    <div className={layout.blogDivider} />

    <NewsletterSignupForm />
  </div>
);
